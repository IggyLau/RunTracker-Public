"""Fill a new database with made-up runs and nights, so you can try the Lab without an account.

    python docs/demo/seed.py data/demo.db
    GARMIN_API_KEY= GOOGLE_CLIENT_ID= DB_PATH=data/demo.db uvicorn app.main:app

Nobody ran these runs or slept these nights. They come from a random number generator
with a fixed seed. A few effects are planted on purpose (PLANTED below), so you can check
that the Lab finds them again. The screenshots in the README were made from this data.

It only writes to a new file and stops if the file already exists.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEED, DAYS = 7, 140

# The true answers. The Lab only sees the runs and nights, never these numbers.
PLANTED = {
    "heat": 8.0,        # s/km slower at the same heart rate, for every 5 °C warmer
    "short_night": 7.0,  # s/km slower, for each hour less sleep than usual
    "fitness": -3.0,    # s/km per month: getting fitter over time
    "sleep_rhr": 1.5,   # bpm higher resting heart rate, for each hour less sleep
    "load_rhr": 1.2,    # bpm higher the next morning, for every 100 of training load
}
USUAL_SLEEP, ZONE_TOPS = 430, (114, 133, 152, 171)
# Monday to Sunday: kind of run and how likely it is that day
WEEK = [("easy", .55), ("hard", .9), ("easy", .8), ("easy", .6), ("easy", .1), ("easy", .8), ("long", .9)]


def make_run(rnd: random.Random, rid: int, day: date, kind: str, n: int, short_h: float) -> tuple[dict, dict]:
    """One run as 10-second pieces, the shape the app stores after a real sync."""
    hour = rnd.choice([6, 7, 7, 8, 12, 17, 18, 19])
    temp = 21 - 7 * math.sin((n - 45) / DAYS * math.pi) + (2 if 11 < hour < 18 else 0) + rnd.gauss(0, 3)
    feels = temp + rnd.gauss(0.5, 1)
    p150 = (352 + PLANTED["heat"] / 5 * (feels - 18) + PLANTED["short_night"] * short_h
            + PLANTED["fitness"] / 30 * n + rnd.gauss(0, 7))  # pace at 150 bpm, s/km
    minutes = {"easy": rnd.randint(38, 62), "hard": 58, "long": rnd.randint(85, 115)}[kind]
    steady_hr, cadence = rnd.gauss(145, 3), rnd.gauss(170, 2.5)
    drift = max(0, 1 + .05 * (minutes - 40) + .12 * (feels - 15) + rnd.gauss(0, 1.2)) / 100
    pieces, hrs, cads, alts, zones = [], [], [], [], [0.0] * 5
    height = rnd.uniform(4, 16)
    for i in range(minutes * 6):
        m, share = i / 6, i / (minutes * 6)
        rep = kind == "hard" and 14 <= m < 44 and (m - 14) % 6 < 4.4  # 5 x about 4 min fast
        hr = (174 if rep else 150 if kind == "hard" and 14 <= m < 44 else steady_hr) * (1 + 2 * drift * (share - .5))
        pace = 255 if rep else p150 * 150 / hr
        pieces.append([10, round(10000 / (pace + rnd.gauss(0, 5)), 1)])
        hrs.append(round(hr + rnd.gauss(0, 1.5)))
        cads.append(round(cadence + (9 if rep else 0) + rnd.gauss(0, 1.5)))
        alts.append(round(60 + height * math.sin(m / 6), 1))
        zones[sum(hrs[-1] >= top for top in ZONE_TOPS)] += 1 / 6
    metres, secs = sum(p[1] for p in pieces), minutes * 60
    row = {"id": rid, "start_date_local": f"{day}T{hour:02d}:{rnd.randint(0, 59):02d}:00", "name": f"Made-up {kind} run",
           "sport_type": "Run", "distance": round(metres), "moving_time": secs, "elapsed_time": secs,
           "average_heartrate": round(sum(hrs) / len(hrs)), "pieces": json.dumps(pieces), "pieces_source": "streams",
           "hr": json.dumps(hrs), "cad": json.dumps(cads), "alt": json.dumps(alts),
           "elev_gain": round(metres / 1000 * rnd.uniform(3, 12)), "fetched_at": 0}
    extras = {"zones": [round(z, 1) for z in zones], "aero_te": 4.2 if kind == "hard" else round(rnd.uniform(2.3, 3.4), 1),
              "load": round(sum(z * (i + 1) for i, z in enumerate(zones)), 1), "temp_c": round(temp, 1),
              "humidity": round(min(95, max(20, rnd.gauss(60, 12)))), "feels_c": round(feels, 1)}
    return row, extras


def make_night(rnd: random.Random, n: int, sleep: float, load_before: float) -> dict:
    short_h = (USUAL_SLEEP - sleep) / 60
    return {"sleep_min": round(sleep), "deep_min": round(sleep * .17 + rnd.gauss(0, 8)),
            "rem_min": round(sleep * .22 + rnd.gauss(0, 10)), "light_min": round(sleep * .61),
            "awake_min": round(max(8, rnd.gauss(38, 10))),
            "rhr": round(52 - .012 * n + PLANTED["sleep_rhr"] * short_h + PLANTED["load_rhr"] / 100 * load_before + rnd.gauss(0, 1.3)),
            "hrv": round(58 * math.exp(-.05 * short_h - .0003 * load_before + rnd.gauss(0, .1)), 1),
            "spo2": round(rnd.gauss(96.3, .5), 1), "resp": round(rnd.gauss(14.2, .4), 1), "skin_temp": round(rnd.gauss(0, .3), 2)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("db", type=Path, help="new database file, for example data/demo.db")
    ap.add_argument("--today", type=date.fromisoformat, default=date.today(), help="pretend today is this date (default: today)")
    a = ap.parse_args()
    path = a.db.resolve()
    if path.exists():
        sys.exit(f"{path} already exists. Pick a new file name, so real data can't be overwritten.")
    os.environ["DB_PATH"] = str(path)  # must be set before the app's settings load
    sys.path.insert(0, str(ROOT))
    from app.core import db

    rnd, runs, nights, load_before = random.Random(SEED), 0, 0, 0.0
    for n in range(DAYS):
        day = a.today - timedelta(days=DAYS - n)
        sleep = min(560, max(250, rnd.gauss(USUAL_SLEEP, 48)))
        if rnd.random() < .93:  # now and then the watch stays off
            db.upsert_health(day.isoformat(), make_night(rnd, n, sleep, load_before))
            nights += 1
        load_before = 0.0
        kind, chance = WEEK[day.weekday()]
        if rnd.random() < chance:
            runs += 1
            row, extras = make_run(rnd, runs, day, kind, n, (USUAL_SLEEP - sleep) / 60)
            db.upsert_run(row)
            db.set_extras({runs: extras})
            load_before = extras["load"]
    print(f"Wrote {runs} made-up runs and {nights} made-up nights to {path}")


if __name__ == "__main__":
    main()
