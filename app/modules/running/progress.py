"""Progress page maths: weekly distance, fitness trend, best efforts, prediction.

Everything here works from the stored 5 s pieces (seconds, metres) and the
per-piece heart rate. Nothing leaves the machine.

Fitness = metres per heartbeat on steady easy running (Efficiency Factor with
pace instead of power), shown as "easy pace at 150 bpm". Either kind of
"fitter" raises it: faster at the same heart rate, or the same pace at a
lower one. Single runs are noisy, so the trend is a 28-day rolling median, not single runs.
"""
from __future__ import annotations

import statistics as st
from datetime import date, timedelta
from typing import Any

REF_HR = 150            # default yardstick heart rate for "easy pace at N bpm"
REF_HR_CHOICES = range(140, 156, 5)


def ref_hr() -> int:
    """The yardstick heart rate you picked on the Progress page (default 150)."""
    from ...core import db
    try:
        v = int(db.kv_get("ref_hr") or REF_HR)
    except (TypeError, ValueError):
        v = REF_HR
    return v if v in REF_HR_CHOICES else REF_HR
WARMUP_MIN, EASY_FAST, EASY_SLOW, STEADY_S, MIN_MINUTES = 10, 300, 480, 20, 10
ROLL_DAYS = 28
EFFORTS = [("1k", 1000), ("5k", 5000), ("10k", 10000), ("Half", 21097.5)]
MARATHON = 42195.0


def easy_efficiency(pieces, hr) -> dict[str, float] | None:
    """Metres per beat over the steady easy minutes of one run, or None."""
    if not hr:
        return None
    chunks, s, m, h = [], 0.0, 0.0, 0.0
    for (ps, pm), ph in zip(pieces, hr):
        s, m, h = s + ps, m + pm, h + (ph or 0) * ps
        if s >= 60:
            chunks.append((s, m, h / s))
            s = m = h = 0.0
    chunks = chunks[WARMUP_MIN:]

    def pace(c):
        return c[0] / (c[1] / 1000) if c[1] else 1e9

    keep = [chunks[i] for i in range(1, len(chunks) - 1)
            if EASY_FAST <= pace(chunks[i]) <= EASY_SLOW and chunks[i][2] > 90
            and abs(pace(chunks[i]) - pace(chunks[i - 1])) <= STEADY_S
            and abs(pace(chunks[i]) - pace(chunks[i + 1])) <= STEADY_S]
    if len(keep) < MIN_MINUTES:
        return None
    speed = st.mean(c[1] / (c[0] / 60) for c in keep)  # m/min
    beats = st.mean(c[2] for c in keep)
    return {"eff": speed / beats, "pace": 60000 / speed, "hr": beats, "minutes": len(keep)}


def pace_at(eff: float, bpm: int | None = None) -> float:
    return 60000 / (eff * (bpm or ref_hr()))


def best_effort(pieces, metres: float) -> float | None:
    """Fastest time (s) to cover `metres` anywhere in the run, or None."""
    T, D = [0.0], [0.0]
    for s, m in pieces:
        T.append(T[-1] + s)
        D.append(D[-1] + m)
    if D[-1] < metres:
        return None
    best, i = None, 0
    for j in range(1, len(D)):
        while D[j] - D[i + 1] >= metres:
            i += 1
        if D[j] - D[i] < metres:
            continue
        seg_m = D[i + 1] - D[i]
        extra = (D[j] - D[i]) - metres  # trim the first piece to the exact distance
        t = T[j] - T[i] - (extra / seg_m * (T[i + 1] - T[i]) if seg_m else 0)
        if best is None or t < best:
            best = t
    return best


def riegel(seconds: float, metres: float, target: float = MARATHON) -> float:
    return seconds * (target / metres) ** 1.06


def fmt_time(sec: float | None) -> str:
    if sec is None:
        return "–"
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _scale(v, lo, hi, a, b):
    return a + (v - lo) / (hi - lo) * (b - a) if hi != lo else (a + b) / 2


def chart(points: list[dict], key: str, w: int = 340, h: int = 150, pad: tuple = (8, 44, 22, 8),
          lo: float | None = None, hi: float | None = None, invert: bool = False, ticks: int = 3) -> dict:
    """Pixel coordinates for a single-axis line chart. pad = top, right, bottom, left.
    Y labels sit on the right and x labels underneath, as in Strava."""
    top, right, bottom, left = pad
    vals = [p[key] for p in points if p.get(key) is not None]
    if not vals:
        return {"w": w, "h": h, "pts": [], "path": "", "area": "", "grid": []}
    lo = min(vals) if lo is None else lo
    hi = max(vals) if hi is None else hi
    if hi == lo:
        hi = lo + 1
    n = len(points)
    x0, x1, y0, y1 = left, w - right, top, h - bottom
    out = []
    for i, p in enumerate(points):
        if p.get(key) is None:
            continue
        x = _scale(i, 0, max(n - 1, 1), x0, x1) if "x" not in p else _scale(p["x"], points[0]["x"], points[-1]["x"], x0, x1)
        y = _scale(p[key], lo, hi, y0, y1) if invert else _scale(p[key], lo, hi, y1, y0)
        out.append({**p, "cx": round(x, 1), "cy": round(y, 1)})
    path = " ".join(("M" if i == 0 else "L") + f"{q['cx']},{q['cy']}" for i, q in enumerate(out))
    area = f"{path} L{out[-1]['cx']},{y1} L{out[0]['cx']},{y1} Z" if out else ""
    grid = []
    for k in range(ticks):
        v = lo + (hi - lo) * k / (ticks - 1)
        y = _scale(v, lo, hi, y0, y1) if invert else _scale(v, lo, hi, y1, y0)
        grid.append({"y": round(y, 1), "v": v})
    return {"w": w, "h": h, "x0": x0, "x1": x1, "y1": y1, "pts": out, "path": path, "area": area, "grid": grid}


def build(runs: list[dict[str, Any]], plan, roles: dict[int, dict], today: date) -> dict[str, Any]:
    """Everything the progress page shows. `runs` need pieces and hr."""
    for r in runs:
        r["day"] = date.fromisoformat(r["start_date_local"][:10])

    # ---- this week and the last 12 weeks ----
    this_mon = monday(today)
    weeks = []
    for k in range(11, -1, -1):
        start = this_mon - timedelta(weeks=k)
        rs = [r for r in runs if start <= r["day"] < start + timedelta(days=7)]
        pw = plan.week_for(start)
        weeks.append({"start": start, "km": sum(r["distance"] for r in rs) / 1000,
                      "minutes": sum(r["moving_time"] for r in rs) / 60, "runs": len(rs),
                      "plan_km": pw.km if pw else None, "label": start.strftime("%b %-d")})
    top = max([w["km"] for w in weeks] + [w["plan_km"] or 0 for w in weeks] + [10])
    top = 10 * -(-top // 10)
    week_chart = chart(weeks, "km", lo=0, hi=top)
    plan_chart = chart(weeks, "plan_km", lo=0, hi=top)
    prev4 = [w["km"] for w in weeks[-5:-1]]

    # ---- fitness: easy pace at 150 bpm ----
    fit = []
    for r in runs:
        e = easy_efficiency(r["pieces"], r.get("hr"))
        if e:
            fit.append({"id": r["id"], "day": r["day"], **e})
    for f in fit:
        window = [g["eff"] for g in fit if f["day"] - timedelta(days=ROLL_DAYS) < g["day"] <= f["day"]]
        f["roll"] = pace_at(st.median(window))
        f["p150"] = pace_at(f["eff"])
        f["x"] = (f["day"] - fit[0]["day"]).days if fit else 0
    fitness = None
    if fit:
        now = fit[-1]["roll"]
        ago = [f for f in fit if f["day"] <= fit[-1]["day"] - timedelta(days=ROLL_DAYS)]
        lo = min(min(f["p150"] for f in fit), min(f["roll"] for f in fit)) - 5
        hi = max(max(f["p150"] for f in fit), max(f["roll"] for f in fit)) + 5
        fitness = {
            "now": now, "change": (ago[-1]["roll"] - now) if ago else None,  # + = faster
            "dots": chart(fit, "p150", lo=lo, hi=hi, invert=True),
            "line": chart(fit, "roll", lo=lo, hi=hi, invert=True),
            "lo": lo, "hi": hi, "n": len(fit), "first": fit[0]["day"], "last": fit[-1]["day"],
        }

    # ---- best efforts ----
    efforts = {}
    for name, metres in EFFORTS:
        rows = []
        for r in runs:
            t = best_effort(r["pieces"], metres)
            if t:
                rows.append({"id": r["id"], "day": r["day"], "t": t, "pace": t / (metres / 1000)})
        rows.sort(key=lambda x: x["t"])
        recent = [x for x in rows if x["day"] > today - timedelta(days=42)]
        efforts[name] = {"metres": metres, "top": rows[:3], "recent": recent[0] if recent else None,
                         "n": len(rows)}

    # ---- marathon prediction from the last 6 weeks of training ----
    preds = []
    for name, metres in EFFORTS[1:]:
        rec = efforts[name]["recent"]
        if rec:
            preds.append({"from": name, "t": riegel(rec["t"], metres), "src": rec})
    preds.sort(key=lambda p: p["t"])

    # ---- training log (this week and last) and streak ----
    log = []
    for k in (0, 1):
        start = this_mon - timedelta(weeks=k)
        days = []
        for i in range(7):
            d = start + timedelta(days=i)
            rs = [r for r in runs if r["day"] == d]
            km = sum(r["distance"] for r in rs) / 1000
            tag = next((roles[r["id"]]["tag"] for r in rs if r["id"] in roles and roles[r["id"]]["tag"] != "E"),
                       "E" if rs else None)
            days.append({"d": d, "km": km, "tag": tag, "future": d > today,
                         "r": 0 if not rs else round(min(14, 5 + km * 0.55), 1)})
        log.append({"label": "This week" if k == 0 else "Last week", "days": days,
                    "minutes": sum(r["moving_time"] for r in runs
                                   if start <= r["day"] < start + timedelta(days=7)) / 60})
    streak, k = 0, 0
    while True:
        start = this_mon - timedelta(weeks=k)
        n = sum(1 for r in runs if start <= r["day"] < start + timedelta(days=7))
        if n >= 3:
            streak += 1
        elif k > 0:  # the current week can still get there
            break
        k += 1
        if k > 104:
            break

    return {"weeks": weeks, "this": weeks[-1], "week_chart": week_chart, "plan_chart": plan_chart,
            "top": top, "avg4": sum(prev4) / len(prev4) if prev4 else 0,
            "fitness": fitness, "efforts": efforts, "preds": preds, "log": log, "streak": streak}


# ---- matched runs (shown under a run's splits) ----
SIMILAR_PCT, MATCH_ROWS = 0.20, 8


def _avg_hr(r: dict[str, Any]) -> float | None:
    hr = r.get("hr")
    if hr:
        pairs = [(p[0], h) for p, h in zip(r["pieces"], hr) if h]
        secs = sum(s for s, _ in pairs)
        if secs:
            return sum(s * h for s, h in pairs) / secs
    return r.get("average_heartrate")


def matched(run_id: int, runs: list[dict[str, Any]], roles: dict[int, dict]) -> dict[str, Any] | None:
    """Other runs to compare this one with, and whether it shows you're fitter.

    Same route first: the route number set at sync (start and end within
    200 m, distance within 10%). If you've never repeated the route, fall
    back to similar runs: same kind (easy or a Q session) and distance
    within 20%. Raw pace swings with the workout, so the comparison is
    easy pace at 150 bpm where both runs have it, else pace and heart rate
    side by side. Only runs of the same kind are compared.
    """
    me = next((r for r in runs if r["id"] == run_id), None)
    if not me:
        return None

    def kind(r):
        tag = (roles.get(r["id"]) or {}).get("tag")
        return "E" if tag in (None, "E") else "Q"

    my_kind = kind(me)
    if me.get("route") is not None:
        peers = [r for r in runs if r.get("route") == me["route"]]
    else:
        peers = []
    mode = "route"
    if len(peers) < 2:
        mode = "similar"
        peers = [r for r in runs if kind(r) == my_kind and r["distance"] > 0
                 and abs(r["distance"] - me["distance"]) <= SIMILAR_PCT * me["distance"]]
    if len(peers) < 2:
        return None

    rows = []
    for r in sorted(peers, key=lambda x: x["start_date_local"]):
        e = easy_efficiency(r["pieces"], r.get("hr"))
        rows.append({"id": r["id"], "day": date.fromisoformat(r["start_date_local"][:10]),
                     "km": r["distance"] / 1000, "pace": r["moving_time"] / (r["distance"] / 1000),
                     "hr": _avg_hr(r), "p150": pace_at(e["eff"]) if e else None,
                     "tag": (roles.get(r["id"]) or {}).get("tag") or "", "kind": kind(r), "me": r["id"] == run_id})
    mine = next(x for x in rows if x["me"])
    before = [x for x in rows if x["day"] < mine["day"] and x["kind"] == my_kind]

    verdict = None
    if before:
        with150 = [x["p150"] for x in before if x["p150"]]
        if mine["p150"] and with150:
            diff = st.median(with150) - mine["p150"]  # + = faster at the same heart rate
            verdict = {"metric": "p150", "diff": diff, "n": len(with150)}
        else:
            hrs = [x["hr"] for x in before if x["hr"]]
            verdict = {"metric": "raw", "diff": st.median(x["pace"] for x in before) - mine["pace"],
                       "hr_diff": (mine["hr"] - st.median(hrs)) if hrs and mine["hr"] else None, "n": len(before)}

    trend = [x for x in rows if x["p150"] and x["kind"] == my_kind]
    spark = None
    if len(trend) >= 3:
        lo, hi = min(x["p150"] for x in trend) - 5, max(x["p150"] for x in trend) + 5
        for x in trend:
            x["x"] = (x["day"] - trend[0]["day"]).days
        spark = chart(trend, "p150", w=320, h=90, pad=(8, 40, 18, 8), lo=lo, hi=hi, invert=True)

    shown = rows[-MATCH_ROWS:]
    if not any(x["me"] for x in shown):
        shown = rows[-(MATCH_ROWS - 1):] + [mine]
    return {"mode": mode, "count": len(rows), "rows": list(reversed(shown)), "verdict": verdict,
            "spark": spark, "kind": my_kind, "first": rows[0]["day"]}


# ---------------------------------------------------------------- training load and sleep cards

LOAD_DAYS, SLEEP_DAYS = 84, 56
MIN_SLEEP = 180  # shorter means the watch came off


def training_card(runs: list[dict[str, Any]], today: date) -> dict[str, Any] | None:
    """Fitness, fatigue and form for the last 12 weeks (see load.py)."""
    from . import load as load_model
    first = min((r["start_date_local"][:10] for r in runs if r.get("load")), default=None)
    if not first:
        return None
    series = load_model.daily(runs, date.fromisoformat(first), today)
    recent = [dict(s, x=i) for i, s in enumerate(series[-LOAD_DAYS:])]
    for s in recent:
        s["day"] = date.fromisoformat(s["date"])
    hi = max(max(s["fitness"], s["fatigue"]) for s in recent) * 1.1 or 1
    fit = chart(recent, "fitness", h=150, lo=0, hi=hi)
    fat = chart(recent, "fatigue", h=150, lo=0, hi=hi)
    m = max(abs(s["form"]) for s in recent) or 1
    bars, w, x0, x1, mid, half = [], 340, 8, 340 - 44, 30, 24
    step = (x1 - x0) / max(len(recent), 1)
    for i, s in enumerate(recent):
        hgt = abs(s["form"]) / m * half
        bars.append({"x": round(x0 + i * step, 1), "w": round(max(step - 1, 1), 1),
                     "y": round(mid - hgt if s["form"] >= 0 else mid, 1), "h": round(max(hgt, 0.5), 1),
                     "up": s["form"] >= 0, "day": s["day"], "form": s["form"]})
    now = series[-1]
    word = ("fresh" if now["form"] > 5 else "carrying recent work" if now["form"] < -10 else "balanced")
    return {"fit": fit, "fat": fat, "bars": bars, "bw": w, "mid": mid, "x0": x0, "x1": x1, "now": now, "word": word,
            "settling": now["settling"], "first": date.fromisoformat(first)}


def sleep_card(health: list[dict[str, Any]], today: date) -> dict[str, Any] | None:
    """The last 8 weeks of nights. Untracked nights stay visible as NA."""
    by = {h["date"]: h for h in health}
    start = today - timedelta(days=SLEEP_DAYS - 1)
    if not health or max(by) < start.isoformat():
        return None
    first_health = min(by)
    nights, x0, x1, top, base = [], 8, 340 - 44, 8, 128
    step = (x1 - x0) / SLEEP_DAYS
    full = 600  # 10 h = full height
    tracked = []
    for i in range(SLEEP_DAYS):
        d = start + timedelta(days=i)
        h = by.get(d.isoformat()) or {}
        mins = h.get("sleep_min")
        ok = mins is not None and mins >= MIN_SLEEP
        before = d.isoformat() < first_health
        x = round(x0 + i * step, 1)
        n = {"day": d, "x": x, "w": round(max(step - 1.5, 1), 1), "ok": ok, "before": before}
        if ok:
            tracked.append(mins)
            hgt = min(mins, full) / full * (base - top)
            n.update(y=round(base - hgt, 1), h=round(hgt, 1), mins=mins, deep=h.get("deep_min"), rem=h.get("rem_min"))
        nights.append(n)
    if not tracked:
        return None
    med = sorted(tracked)[len(tracked) // 2]
    return {"nights": nights, "x0": x0, "x1": x1, "base": base, "w": 340, "h": 150,
            "median": med, "median_y": round(base - min(med, full) / full * (base - top), 1),
            "grid": [{"y": round(base - hh * 60 / full * (base - top), 1), "label": f"{hh}h"} for hh in (4, 6, 8, 10)],
            "missing": sum(1 for n in nights if not n["ok"] and not n["before"]),
            "count": sum(1 for n in nights if not n["before"])}
