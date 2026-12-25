"""Temperature and humidity during each run, from Open-Meteo (free, no key).

Privacy: only the start point rounded to 2 decimals (about 1 km) and the run
dates are sent. Only the weather is stored, never the location.
Docs: https://open-meteo.com/en/docs/historical-forecast-api
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

import httpx

URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"


def _area(a: dict[str, Any]) -> tuple[float, float] | None:
    if a.get("startLatitude") is None or a.get("startLongitude") is None:
        return None
    return round(a["startLatitude"], 2), round(a["startLongitude"], 2)


def for_runs(acts: list[dict[str, Any]]) -> dict[int, dict[str, float]]:
    """Activity id -> {temp_c, humidity, feels_c}, averaged over the hours the run spans.
    One request per ~1 km start area. Treadmill runs and runs without GPS are skipped."""
    groups: dict[tuple[float, float], list[dict]] = defaultdict(list)
    for a in acts:
        area = _area(a)
        if area and "treadmill" not in (a.get("activityType") or {}).get("typeKey", ""):
            groups[area].append(a)
    out: dict[int, dict[str, float]] = {}
    for (lat, lon), runs in groups.items():
        days = sorted(r["startTimeLocal"][:10] for r in runs)
        r = httpx.get(URL, params={"latitude": lat, "longitude": lon, "start_date": days[0], "end_date": days[-1],
                                   "hourly": "temperature_2m,relative_humidity_2m,apparent_temperature",
                                   "timezone": "auto"}, timeout=30)
        r.raise_for_status()
        h = r.json()["hourly"]
        idx = {t: i for i, t in enumerate(h["time"])}
        for a in runs:
            start = datetime.fromisoformat(a["startTimeLocal"].replace(" ", "T"))
            end = start + timedelta(seconds=float(a.get("duration") or a.get("movingDuration") or 0))
            hours, t = [], start.replace(minute=0, second=0)
            while t <= end:
                i = idx.get(t.strftime("%Y-%m-%dT%H:00"))
                if i is not None and h["temperature_2m"][i] is not None:
                    hours.append(i)
                t += timedelta(hours=1)
            if hours:
                avg = lambda k: round(sum(h[k][i] for i in hours) / len(hours), 1)
                out[int(a["activityId"])] = {"temp_c": avg("temperature_2m"), "humidity": avg("relative_humidity_2m"),
                                             "feels_c": avg("apparent_temperature")}
    return out
