"""Garmin Connect Personal API: pull activities, and runs from the watch's FIT files.

Flow: personal API key -> 24 h bearer token -> activity list.
Every activity is stored. Runs also get a FIT download -> laps and per-second
distance -> the same pieces the Strava path builds, so the grader doesn't change.
Other activities are stored from the summary only: no FIT download, no pieces.
Their type is the raw Garmin typeKey, so labels can change without a re-sync.
Run analytics, routes and weather only ever see runs.

The key is read from the GARMIN_API_KEY env var. The bearer token is kept in
memory only. The raw FIT file is not stored (it holds GPS traces).
"""
from __future__ import annotations

import base64
import io
import math
import json
import time
import zipfile
from typing import Any

import fitdecode
import httpx

from ...core import config, db
from . import weather
from .analysis import build_pieces, series_from_streams

BASE = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
PAGE = 100

# Garmin typeKey -> the sport_type names the grader already knows (RUN_TYPES)
RUN_TYPE_MAP = {
    "running": "Run", "street_running": "Run", "track_running": "Run",
    "treadmill_running": "VirtualRun", "indoor_running": "VirtualRun", "virtual_run": "VirtualRun",
    "trail_running": "TrailRun",
}

_token: dict[str, Any] = {}


class GarminNotConfigured(Exception):
    pass


def is_configured() -> bool:
    return bool(config.GARMIN_API_KEY)


def access_token() -> str:
    if not config.GARMIN_API_KEY:
        raise GarminNotConfigured()
    if _token.get("exp", 0) - 3600 > time.time():
        return _token["value"]
    r = httpx.post(BASE + TOKEN_PATH, headers={"Authorization": f"ApiKey {config.GARMIN_API_KEY}", "Accept": "*/*"},
                   timeout=30)
    r.raise_for_status()
    tok = r.text.strip()
    claims = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))
    _token.update(value=tok, exp=claims.get("exp", time.time() + 3600))
    return tok


def _get(path: str, params: dict[str, Any] | None = None, accept: str = "application/json") -> httpx.Response:
    r = httpx.get(BASE + path, params=params, timeout=60,
                  headers={"Authorization": f"Bearer {access_token()}", "Accept": accept})
    if r.status_code == 429:
        raise RuntimeError("Garmin rate limit reached; try again later.")
    r.raise_for_status()
    return r


def list_activities(since_iso: str) -> list[dict[str, Any]]:
    out, start = [], 0
    while True:
        batch = _get("/activitylist-service/activities/search/activities",
                     {"start": start, "limit": PAGE, "startDate": since_iso}).json()
        out += batch
        if len(batch) < PAGE:
            return out
        start += PAGE


def list_runs(since_iso: str) -> list[dict[str, Any]]:
    return [a for a in list_activities(since_iso) if is_run(a)]


def sport_type(summary: dict[str, Any]) -> str:
    """Run names the grader knows, else the raw Garmin typeKey, else "other"."""
    key = (summary.get("activityType") or {}).get("typeKey")
    return RUN_TYPE_MAP.get(key) or key or "other"


def is_run(summary: dict[str, Any]) -> bool:
    return sport_type(summary) in db.RUN_TYPES


def parse_fit(fit_bytes: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    """FIT -> (Strava-shaped detail with laps, Strava-shaped streams)."""
    laps, times, dists, hrs, cads, alts = [], [], [], [], [], []
    t0 = None
    with fitdecode.FitReader(io.BytesIO(fit_bytes)) as fr:
        for f in fr:
            if not isinstance(f, fitdecode.FitDataMessage):
                continue
            if f.name == "lap":
                laps.append({
                    "distance": float(f.get_value("total_distance", fallback=0) or 0),
                    "moving_time": float(f.get_value("total_timer_time", fallback=0) or 0),
                    "elapsed_time": float(f.get_value("total_elapsed_time", fallback=0) or 0),
                    "trigger": str(f.get_value("lap_trigger", fallback="")),
                })
            elif f.name == "record":
                d = f.get_value("distance", fallback=None)
                ts = f.get_value("timestamp", fallback=None)
                if d is None or ts is None:
                    continue
                t0 = t0 or ts
                times.append((ts - t0).total_seconds())
                dists.append(float(d))
                h = f.get_value("heart_rate", fallback=None)
                hrs.append(float(h) if h else None)
                # Running cadence is stored per foot (strides/min); double it for steps/min.
                c = f.get_value("cadence", fallback=None)
                fc = f.get_value("fractional_cadence", fallback=None) or 0
                cads.append(2 * (float(c) + float(fc)) if c else None)
                a = f.get_value("enhanced_altitude", fallback=None)
                if a is None:
                    a = f.get_value("altitude", fallback=None)
                alts.append(float(a) if a is not None else None)
    return {"laps": laps}, {"time": {"data": times}, "distance": {"data": dists}, "heartrate": {"data": hrs},
                            "cadence": {"data": cads}, "altitude": {"data": alts}}


def download_fit(activity_id: int) -> bytes:
    data = _get(f"/download-service/files/activity/{activity_id}",
                accept="application/zip, application/x-zip-compressed, application/octet-stream").content
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".fit"))
        return z.read(name)


def store(summary: dict[str, Any]) -> None:
    aid = int(summary["activityId"])
    if not is_run(summary):
        return _store_other(aid, summary)
    detail, streams = parse_fit(download_fit(aid))
    detail.update(distance=summary.get("distance", 0.0), moving_time=summary.get("movingDuration", 0))
    # Streams first: most runs have no lap presses, and the rolling-average grader
    # finds reps in the stream. Laps are only a fallback when there's no stream.
    pieces, source = build_pieces({**detail, "laps": []}, streams)
    if source == "summary":
        pieces, source = build_pieces(detail, None)
    t = streams["time"]["data"]
    hr = series_from_streams(t, streams["heartrate"]["data"]) if source == "streams" else []
    cad = series_from_streams(t, streams["cadence"]["data"]) if source == "streams" else []
    alt = series_from_streams(t, streams["altitude"]["data"]) if source == "streams" else []
    event = (summary.get("eventType") or {}).get("typeKey")
    db.upsert_run({
        "id": aid,
        "start_date_local": summary["startTimeLocal"].replace(" ", "T"),
        "name": summary.get("activityName"),
        "sport_type": sport_type(summary),
        "workout_type": 1 if event == "race" else None,  # Strava's code for a race
        "distance": summary.get("distance", 0.0),
        "moving_time": int(summary.get("movingDuration") or summary.get("duration") or 0),
        "elapsed_time": int(summary.get("elapsedDuration") or summary.get("duration") or 0),
        "average_heartrate": summary.get("averageHR"),
        "pieces": json.dumps([[round(s, 1), round(m, 1)] for s, m in pieces]),
        "pieces_source": f"garmin-{source}",
        "hr": json.dumps(hr) if hr else None,
        "cad": json.dumps(cad) if cad else None,
        "alt": json.dumps(alt) if alt else None,
        "elev_gain": summary.get("elevationGain"),
        "raw": None,
        "fetched_at": int(time.time()),
    })


def _store_other(aid: int, summary: dict[str, Any]) -> None:
    """Non-runs come from the summary alone. The timer duration comes first:
    Garmin's movingDuration is near zero for strength or yoga."""
    db.upsert_run({
        "id": aid,
        "start_date_local": summary["startTimeLocal"].replace(" ", "T"),
        "name": summary.get("activityName"),
        "sport_type": sport_type(summary),
        "distance": summary.get("distance") or None,
        "moving_time": int(summary.get("duration") or summary.get("movingDuration") or summary.get("elapsedDuration") or 0),
        "elapsed_time": int(summary.get("elapsedDuration") or summary.get("duration") or 0),
        "average_heartrate": summary.get("averageHR"),
        "pieces": "[]",
        "elev_gain": summary.get("elevationGain"),
        "raw": None,
        "fetched_at": int(time.time()),
    })


def _metres(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r, p1, p2 = 6371000, math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


ROUTE_ENDS_M, ROUTE_DIST_PCT = 200, 0.10


def group_routes(acts: list[dict[str, Any]]) -> dict[int, int | None]:
    """Activity id -> route number. Two runs share a route when both their
    starts and their ends are within 200 m and their distances within 10%
    (the rule Strava describes for matched runs). Each run is compared with
    the first run of a group, so a group can't drift along a chain of runs.
    Works in memory on the activity list; only the route number is stored."""
    groups: list[dict[str, Any]] = []
    out: dict[int, int | None] = {}
    keys = ("startLatitude", "startLongitude", "endLatitude", "endLongitude")
    for a in sorted(acts, key=lambda x: x.get("startTimeLocal", "")):
        aid = int(a["activityId"])
        if not all(a.get(k) is not None for k in keys) or not a.get("distance"):
            out[aid] = None
            continue
        for g in groups:
            f = g["first"]
            if (_metres(a["startLatitude"], a["startLongitude"], f["startLatitude"], f["startLongitude"]) <= ROUTE_ENDS_M
                    and _metres(a["endLatitude"], a["endLongitude"], f["endLatitude"], f["endLongitude"]) <= ROUTE_ENDS_M
                    and abs(a["distance"] - f["distance"]) <= ROUTE_DIST_PCT * max(a["distance"], f["distance"])):
                out[aid] = g["id"]
                break
        else:
            groups.append({"id": aid, "first": a})
            out[aid] = aid
    return out


def zone_extras(a: dict[str, Any]) -> dict[str, Any]:
    """Minutes per Garmin HR zone, Training Effect, and a training load from them.
    Load is Edwards' TRIMP: minutes in zone n count n times (zone 5 = 5 per minute)."""
    zones = [round((a.get(f"hrTimeInZone_{i}") or 0) / 60, 1) for i in range(1, 6)]
    return {"zones": zones, "aero_te": a.get("aerobicTrainingEffect"),
            "load": round(sum(m * (i + 1) for i, m in enumerate(zones)), 1) if any(zones) else None}


def sync(since_iso: str, regrade: bool = False) -> dict[str, int]:
    """Import activities we don't have yet. An activity is stored again when its type changed in Garmin.
    regrade=True re-processes all of them."""
    have = {} if regrade else db.known_types()
    new = 0
    acts = list_activities(since_iso)
    for a in acts:
        aid = int(a["activityId"])
        if aid in have and have[aid] == sport_type(a):
            continue
        store(a)
        new += 1
    runs = [a for a in acts if is_run(a)]
    db.set_routes(group_routes(runs))
    # Zones, load and weather come from the summaries, so old runs get them without re-downloading.
    need = db.missing_weather_ids() | ({int(a["activityId"]) for a in runs} if regrade else set())
    todo = [a for a in runs if int(a["activityId"]) in need]
    extras = {int(a["activityId"]): zone_extras(a) for a in todo}
    try:
        for rid, w in weather.for_runs(todo).items():
            extras.setdefault(rid, {}).update(w)
    except httpx.HTTPError:
        pass  # weather is a nice-to-have; try again next sync
    db.set_extras(extras)
    db.kv_set("last_sync", int(time.time()))
    return {"new": new}
