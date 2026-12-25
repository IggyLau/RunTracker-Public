"""The Lab's data: three tables the page can cross any way you like.

  runs     one row per run: pace, HR, cadence, stride, climbing, fitness
           (easy pace at 150 bpm), HR drift, time of day, training load.
  minutes  one row per steady minute of running: pace, HR, cadence, stride,
           grade. Thousands of points, so within-run questions like "which
           cadence gives the lowest HR at 5:30/km" have enough data.
  days     one row per day: Fitbit sleep, resting HR, HRV and vitals, plus
           that day's running km and the 7 days before.

Health values join runs by date in the browser, so the page can shift them
("sleep 1 night before", "HRV 2 days later") without asking the server.
Everything stays on this machine.
"""
from __future__ import annotations

import math
import statistics as st
from datetime import date, timedelta
from typing import Any

from ..running import load as load_model
from ..running.progress import easy_efficiency, pace_at

WARMUP_MIN = 5          # skip the first minutes of a run in the minute table
WALK_CADENCE = 140      # below this it's walking or standing
FAST, SLOW = 180, 600   # plausible running pace, s/km
MIN_RUN_KM = 2.0        # shorter runs (shake-outs, watch mistakes) are left out of the Lab
MIN_SLEEP_MIN = 180     # a night with less tracked sleep is a watch taken off, not a real night

# (key, label, unit, better, description). better: +1 higher is better, -1 lower is better, 0 neutral.
RUN_METRICS = [
    ("pace", "Pace", "s/km", -1, "Average moving pace of the run."),
    ("hr", "Avg heart rate", "bpm", 0, "Average heart rate over the run."),
    ("cad", "Cadence", "spm", 0, "Steps per minute while running (walking left out)."),
    ("stride", "Stride length", "m", 0, "Distance per step while running."),
    ("km", "Distance", "km", 0, "Length of the run."),
    ("minutes", "Duration", "min", 0, "Moving time."),
    ("climb", "Climbing", "m/km", 0, "Metres climbed per km."),
    ("p150", "Easy pace at 150 bpm", "s/km", -1,
     "Your fitness on this run: the pace you'd hold at 150 bpm, from steady easy minutes. Faster means fitter. "
     "150 is just a fixed yardstick, not a target, so it keeps working as your easy heart rate drops."),
    ("p150_trend", "Easy pace vs your trend", "s/km", -1,
     "How much slower (+) or faster (−) this run's easy pace at 150 bpm was than your median over the 4 weeks "
     "before. This takes out your fitness trend, so things like sleep or heat can show."),
    ("drift", "HR drift", "%", -1, "How much less distance per heartbeat in the second half than the first. Under 5% is a good aerobic sign."),
    ("hour", "Start time", "h", 0, "Time of day the run started."),
    ("feels_c", "Feels-like temperature", "°C", 0, "Apparent temperature during the run (heat and humidity), from Open-Meteo."),
    ("humidity", "Humidity", "%", 0, "Relative humidity during the run."),
    ("load", "Training load", "", 0, "How hard the run was overall: minutes in each Garmin heart-rate zone, zone 5 counting five times zone 1."),
    ("aero_te", "Aerobic Training Effect", "", 0, "Garmin's 0–5 score for how much the run built aerobic fitness."),
    ("z45", "Minutes hard (zones 4–5)", "min", 0, "Time in your top two Garmin heart-rate zones."),
    ("km7", "Km in the 7 days before", "km", 0, "Running volume in the week before this run."),
    ("since_hard", "Days since last hard run", "days", 0, "Days since your last hard run (plan Q session, Training Effect 4+, or 20+ min in zones 4–5)."),
]
MINUTE_METRICS = [
    ("pace", "Pace", "s/km", -1, "Pace over this minute."),
    ("hr", "Heart rate", "bpm", 0, "Heart rate over this minute."),
    ("cad", "Cadence", "spm", 0, "Steps per minute."),
    ("stride", "Stride length", "m", 0, "Distance per step."),
    ("grade", "Grade", "%", 0, "Uphill (+) or downhill (−) over this minute."),
    ("t", "Minutes into the run", "min", 0, "How far into the run this minute was."),
]
BODY_METRICS = [
    ("sleep_min", "Sleep", "min", 1, "Time asleep the night before (the night ending that morning)."),
    ("deep_min", "Deep sleep", "min", 1, "Minutes of deep sleep that night."),
    ("rem_min", "REM sleep", "min", 1, "Minutes of REM sleep that night."),
    ("awake_min", "Awake in the night", "min", -1, "Minutes awake during the night."),
    ("rhr", "Resting HR", "bpm", -1, "Fitbit's resting heart rate for the day."),
    ("hrv", "HRV", "ms", 1, "Fitbit's average overnight heart rate variability (RMSSD)."),
    ("spo2", "Blood oxygen", "%", 1, "Average overnight blood oxygen."),
    ("resp", "Breathing rate", "/min", 0, "Average overnight breaths per minute."),
    ("skin_temp", "Skin temp vs baseline", "°C", 0, "Nightly skin temperature minus Fitbit's baseline for you."),
]
BASELINE_METRICS = [
    ("sleep_vs", "Sleep vs your usual", "min", 1,
     "Last night's sleep minus your typical night (median of the 4 weeks before). −60 means an hour less than usual."),
    ("debt3", "Sleep debt, last 3 nights", "min", -1,
     "How far short of your usual you slept over the last 3 nights, added up. 0 is normal; 90 means 1.5 hours short."),
    ("hrv_vs", "HRV vs your usual", "%", 1,
     "Your 7-day average HRV compared with the 4 weeks before. Single mornings are noisy; the weekly average is what "
     "coaches use. 10% or more below usual often means stress, fatigue or illness."),
    ("rhr_vs", "Resting HR vs your usual", "bpm", -1,
     "This morning's resting heart rate minus your typical one (median of the 4 weeks before). A few beats up can mean fatigue."),
]
LOAD_METRICS = [
    ("fitness", "Fitness (6-week load)", "", 1, "Your average daily training load over about 6 weeks. Builds slowly."),
    ("fatigue", "Fatigue (1-week load)", "", -1, "Your average daily training load over about a week. Rises fast after hard days."),
    ("form", "Form", "", 0, "Fitness minus fatigue, going into the day. Below 0 you're carrying recent work; above 0 you're fresh."),
]
BYDATE_METRICS = BODY_METRICS + BASELINE_METRICS + LOAD_METRICS
DAY_METRICS = BYDATE_METRICS + [
    ("load_day", "Training load that day", "", 0, "Total training load of that day's runs."),
    ("km_day", "Km run that day", "km", 0, "Distance run that day."),
    ("km7", "Km in the 7 days before", "km", 0, "Running volume in the week before."),
    ("hard_day", "Hard run that day", "0/1", 0, "1 if that day had a hard run."),
    ("ran_day", "Ran that day", "0/1", 0, "1 if you ran that day, 0 for a rest day. As a curve: the chance of a run."),
]
GROUPS = {**{k: "Body (Fitbit)" for k, *_ in BODY_METRICS}, **{k: "Body vs your usual" for k, *_ in BASELINE_METRICS},
          **{k: "Training load" for k, *_ in LOAD_METRICS}}
HARD_TE, HARD_Z45 = 4.0, 20  # Garmin aerobic Training Effect, minutes in zones 4-5


def _r(v, n=1):
    return None if v is None else round(v, n)


def run_row(r: dict[str, Any], kind: str, tag: str) -> dict[str, Any]:
    pieces, hr, cad, alt = r["pieces"], r.get("hr") or [], r.get("cad") or [], r.get("alt") or []
    secs = sum(p[0] for p in pieces) or 1
    metres = r["distance"]
    hr_pairs = [(p[0], h) for p, h in zip(pieces, hr) if h]
    run_cad = [(p[0], c) for p, c in zip(pieces, cad) if c and c >= WALK_CADENCE]
    cad_s = sum(s for s, _ in run_cad)
    avg_cad = sum(s * c for s, c in run_cad) / cad_s if cad_s else None
    steps = sum(s * c / 60 for s, c in run_cad)
    run_m = sum(p[1] for p, c in zip(pieces, cad) if c and c >= WALK_CADENCE)
    e = easy_efficiency(pieces, hr)
    day = date.fromisoformat(r["start_date_local"][:10])
    return {
        "id": r["id"], "date": day.isoformat(), "kind": kind, "tag": tag,
        "pace": _r(r["moving_time"] / (metres / 1000)) if metres else None,
        "hr": _r(sum(s * h for s, h in hr_pairs) / sum(s for s, _ in hr_pairs)) if hr_pairs else _r(r.get("average_heartrate")),
        "cad": _r(avg_cad), "stride": _r(run_m / steps, 2) if steps else None,
        "km": _r(metres / 1000, 2), "minutes": _r(secs / 60),
        "climb": _r(r["elev_gain"] / (metres / 1000)) if r.get("elev_gain") is not None and metres else None,
        "p150": _r(pace_at(e["eff"])) if e else None,
        "drift": _r(hr_drift(pieces, hr)), "hour": _r(int(r["start_date_local"][11:13]) + int(r["start_date_local"][14:16]) / 60),
        "feels_c": r.get("feels_c"), "humidity": r.get("humidity"), "load": r.get("load"), "aero_te": _r(r.get("aero_te")),
        "z45": _r(sum((r.get("zones") or [0] * 5)[3:])) if r.get("zones") else None,
    }


def hr_drift(pieces, hr) -> float | None:
    """How much less distance per heartbeat in the second half than the first, in %
    (Friel's aerobic decoupling). Only for runs of 40+ minutes; first 10 minutes skipped."""
    if not hr:
        return None
    t, rows = 0.0, []
    for (s, m), h in zip(pieces, hr):
        t += s
        if t > 600 and h:
            rows.append((s, m, h))
    if sum(x[0] for x in rows) < 30 * 60:
        return None
    half = len(rows) // 2

    def eff(xs):
        secs = sum(x[0] for x in xs)
        return (sum(x[1] for x in xs) / secs) / (sum(x[0] * x[2] for x in xs) / secs)

    a, b = eff(rows[:half]), eff(rows[half:])
    return (a - b) / a * 100


def minute_rows(r: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    pieces, hr, cad, alt = r["pieces"], r.get("hr") or [], r.get("cad") or [], r.get("alt") or []
    if not hr or not cad:
        return []
    out, acc, t = [], [], 0.0
    alt_ok = len(alt) == len(pieces)
    for i, (s, m) in enumerate(pieces):
        acc.append(i)
        t += s
        if sum(pieces[j][0] for j in acc) >= 60:
            secs = sum(pieces[j][0] for j in acc)
            dist = sum(pieces[j][1] for j in acc)
            hs = [hr[j] for j in acc if j < len(hr) and hr[j]]
            cs = [cad[j] for j in acc if j < len(cad) and cad[j]]
            pace = secs / (dist / 1000) if dist else None
            if t / 60 > WARMUP_MIN and pace and FAST <= pace <= SLOW and hs and cs and st.mean(cs) >= WALK_CADENCE:
                c = st.mean(cs)
                grade = ((alt[acc[-1]] - alt[acc[0]]) / dist * 100) if alt_ok and dist > 50 else None
                out.append({"run": r["id"], "date": r["start_date_local"][:10], "kind": kind,
                            "pace": round(pace), "hr": round(st.mean(hs)), "cad": round(c),
                            "stride": round(dist / (secs * c / 60), 2), "grade": _r(grade),
                            "t": round(t / 60)})
            acc = []
    return out


def is_hard(r: dict[str, Any], tag: str) -> bool:
    z45 = sum((r.get("zones") or [0] * 5)[3:])
    return tag in ("Q1", "Q2", "RACE") or (r.get("aero_te") or 0) >= HARD_TE or z45 >= HARD_Z45


def _median(v):
    return st.median(v) if v else None


def baselines(hmap: dict[str, dict], d: date) -> dict[str, float | None]:
    """Each body metric compared with your own recent normal (only tracked nights count)."""
    def window(key, a, b):  # values from d-a .. d-b days
        out = []
        for i in range(b, a + 1):
            v = (hmap.get((d - timedelta(days=i)).isoformat()) or {}).get(key)
            if v is not None:
                out.append(v)
        return out
    today = hmap.get(d.isoformat()) or {}
    out: dict[str, float | None] = {"sleep_vs": None, "debt3": None, "hrv_vs": None, "rhr_vs": None}
    usual = window("sleep_min", 28, 1)
    if len(usual) >= 7:
        u = st.median(usual)
        if today.get("sleep_min") is not None:
            out["sleep_vs"] = round(today["sleep_min"] - u)
        last3 = window("sleep_min", 2, 0)
        if len(last3) >= 2:
            out["debt3"] = round(sum(u - v for v in last3) * 3 / len(last3))
    h7, hbase = window("hrv", 6, 0), window("hrv", 34, 7)
    if len(h7) >= 4 and len(hbase) >= 10 and all(v > 0 for v in h7 + hbase):
        ln = lambda v: sum(math.log(x) for x in v) / len(v)
        out["hrv_vs"] = round((math.exp(ln(h7) - ln(hbase)) - 1) * 100, 1)
    rbase = window("rhr", 28, 1)
    if today.get("rhr") is not None and len(rbase) >= 7:
        out["rhr_vs"] = round(today["rhr"] - st.median(rbase), 1)
    return out


def _meta(rows):
    from ..running.progress import ref_hr
    bpm = str(ref_hr())  # the label follows the yardstick heart rate picked on Progress
    return [{"key": k, "label": l.replace("150", bpm), "unit": u, "better": b, "desc": desc.replace("150", bpm),
             "g": GROUPS.get(k)} for k, l, u, b, desc in rows]


def build(runs: list[dict[str, Any]], roles: dict[int, dict], health: list[dict[str, Any]],
          today: date | None = None) -> dict[str, Any]:
    runs = sorted(runs, key=lambda r: r["start_date_local"])
    by_day_km: dict[str, float] = {}
    hard_days: set[str] = set()
    out_runs, out_min = [], []
    for r in runs:
        tag = (roles.get(r["id"]) or {}).get("tag") or ""
        kind = "Q" if is_hard(r, tag) else "E"  # "Q" = hard run, from the plan or from the run itself
        d = r["start_date_local"][:10]
        by_day_km[d] = by_day_km.get(d, 0) + r["distance"] / 1000
        if kind == "Q":
            hard_days.add(d)
        if r["distance"] < MIN_RUN_KM * 1000:  # still counts towards weekly km above
            continue
        out_runs.append(run_row(r, kind, tag))
        out_min += minute_rows(r, kind)

    def km_before(day: date, n: int = 7) -> float:
        return round(sum(by_day_km.get((day - timedelta(days=i)).isoformat(), 0) for i in range(1, n + 1)), 1)

    easy_p150: list[tuple[str, float]] = []
    for row in out_runs:
        day = date.fromisoformat(row["date"])
        row["km7"] = km_before(day)
        row["day_n"] = (day - date.fromisoformat(out_runs[0]["date"])).days  # time trend, for holding it constant
        prev = [q for q in hard_days if q < row["date"]]
        row["since_hard"] = (day - date.fromisoformat(max(prev))).days if prev else None
        # easy pace vs the median of easy runs in the 4 weeks before (fitness trend removed)
        recent = [p for dd, p in easy_p150 if (day - date.fromisoformat(dd)).days <= 28]
        row["p150_trend"] = round(row["p150"] - st.median(recent)) if row["p150"] and len(recent) >= 3 else None
        if row["p150"] and row["kind"] == "E":
            easy_p150.append((row["date"], row["p150"]))

    # Only days with a real tracked night count: no sleep, or a few minutes of it,
    # means the watch was off, and that day's resting HR and HRV aren't trustworthy either.
    hmap = {h["date"]: h for h in health if (h.get("sleep_min") or 0) >= MIN_SLEEP_MIN}
    first = min([*by_day_km, *hmap]) if (by_day_km or hmap) else None
    days = []
    if first:
        end = today or date.today()
        last = max([end.isoformat(), *by_day_km, *hmap])
        loads = {x["date"]: x for x in load_model.daily(runs, date.fromisoformat(first), date.fromisoformat(last))}
        d = date.fromisoformat(first)
        while d.isoformat() <= last:
            iso, h, lm = d.isoformat(), hmap.get(d.isoformat(), {}), loads.get(d.isoformat(), {})
            settled = not lm.get("settling", True)
            days.append({"date": iso, **{k: h.get(k) for k, *_ in BODY_METRICS}, **baselines(hmap, d),
                         **{k: (lm.get(k) if settled else None) for k, *_ in LOAD_METRICS},
                         "load_day": lm.get("load_day"), "km_day": round(by_day_km.get(iso, 0), 1),
                         "km7": km_before(d), "hard_day": 1 if iso in hard_days else 0,
                         "ran_day": 1 if by_day_km.get(iso, 0) > 0 else 0, "tracked": 1 if h else 0})
            d += timedelta(days=1)
    meta = {"runs": _meta(RUN_METRICS), "minutes": _meta(MINUTE_METRICS), "days": _meta(DAY_METRICS),
            "bydate": _meta(BYDATE_METRICS)}
    return {"runs": out_runs, "minutes": out_min, "days": days, "meta": meta, "has_health": bool(hmap)}
