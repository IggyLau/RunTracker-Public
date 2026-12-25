"""Fitness, fatigue and form from each run's training load.

Load per run is Edwards' TRIMP from Garmin's HR zones (minutes in zone n count
n times). Fitness is the 42-day exponentially weighted average of daily load,
fatigue the 7-day one, and form = fitness - fatigue going into the day
(Banister's fitness-fatigue model with the usual textbook time constants,
not fitted to you). Negative form means you're carrying recent work; positive
means fresh. The first ~6 weeks are still settling, because the averages start at 0.
"""
from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

FITNESS_DAYS, FATIGUE_DAYS = 42, 7
SETTLE_DAYS = 42


def daily(runs: list[dict[str, Any]], start: date, end: date) -> list[dict[str, Any]]:
    by_day: dict[str, float] = {}
    for r in runs:
        if r.get("load"):
            d = r["start_date_local"][:10]
            by_day[d] = by_day.get(d, 0) + r["load"]
    kf, ka = 1 - math.exp(-1 / FITNESS_DAYS), 1 - math.exp(-1 / FATIGUE_DAYS)
    fit = fat = 0.0
    out, d, i = [], start, 0
    while d <= end:
        iso = d.isoformat()
        load = by_day.get(iso, 0.0)
        out.append({"date": iso, "load_day": round(load, 1), "fitness": round(fit, 1), "fatigue": round(fat, 1),
                    "form": round(fit - fat, 1), "settling": i < SETTLE_DAYS})  # values going INTO the day
        fit += kf * (load - fit)
        fat += ka * (load - fat)
        d += timedelta(days=1)
        i += 1
    return out
