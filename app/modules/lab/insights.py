"""Insights: a few fixed questions, each answered by one adjusted model.

Raw two-way correlations mix things up: you run faster later in the year,
it's cooler later in the year, and you sleep differently on hard weeks. So
each question is a small multiple regression: the thing we care about, plus
the obvious other causes held constant. The answer is the effect in real
units with a 95% range, and an action only when the range is clear of zero.

The questions are fixed in advance on purpose: mining every pair and
reporting the best one finds chance patterns (the garden of forking paths).
Pure Python on purpose too: five inputs and fifty rows don't need numpy.
"""
from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any


def _solve(a: list[list[float]]) -> list[list[float]] | None:
    """Inverse of a small symmetric matrix by Gauss-Jordan; None if singular."""
    n = len(a)
    m = [row[:] + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-12:
            return None
        m[c], m[p] = m[p], m[c]
        piv = m[c][c]
        m[c] = [v / piv for v in m[c]]
        for r in range(n):
            if r != c and m[r][c]:
                f = m[r][c]
                m[r] = [v - f * w for v, w in zip(m[r], m[c])]
    return [row[n:] for row in m]


def ols(rows: list[dict[str, Any]], y: str, xs: list[str]) -> dict[str, Any] | None:
    """Least squares y ~ 1 + xs on rows with every value present. Returns the
    coefficient, standard error and 95% range for each x, and n."""
    data = [r for r in rows if r.get(y) is not None and all(r.get(x) is not None for x in xs)]
    k = len(xs) + 1
    n = len(data)
    if n < k + 8:  # need some room beyond the number of inputs
        return {"n": n, "too_few": True}
    # centre the inputs so the intercept doesn't swamp the matrix
    means = {x: sum(r[x] for r in data) / n for x in xs}
    X = [[1.0] + [r[x] - means[x] for x in xs] for r in data]
    Y = [float(r[y]) for r in data]
    xtx = [[sum(a[i] * a[j] for a in X) for j in range(k)] for i in range(k)]
    inv = _solve(xtx)
    if inv is None:
        return {"n": n, "too_few": True}
    xty = [sum(a[i] * yy for a, yy in zip(X, Y)) for i in range(k)]
    b = [sum(inv[i][j] * xty[j] for j in range(k)) for i in range(k)]
    rss = sum((yy - sum(bi * ai for bi, ai in zip(b, a))) ** 2 for a, yy in zip(X, Y))
    df = n - k
    s2 = rss / df
    t = 1.96 + 2.4 / df  # close to the t-distribution's 97.5% point for these sample sizes
    out = {"n": n, "df": df, "coef": {}}
    for i, x in enumerate(xs, start=1):
        se = math.sqrt(max(s2 * inv[i][i], 0))
        out["coef"][x] = {"b": b[i], "se": se, "lo": b[i] - t * se, "hi": b[i] + t * se, "t": t}
    return out


def _more_needed(c: dict[str, float], n: int) -> int | None:
    """Rough runs (or days) still needed before the 95% range would clear zero,
    if the effect is really the size we see now. Standard errors shrink like 1/sqrt(n)."""
    if abs(c["b"]) < 1e-9:
        return None
    need = n * (c["t"] * c["se"] / abs(c["b"])) ** 2
    return max(0, math.ceil(need - n))


# Each question: which rows, the outcome, the thing we vary, what's held constant,
# how to scale the effect into a sentence, and what to do if it's clear.
QUESTIONS = [
    {
        "id": "sleep", "level": "runs", "kind": "E", "body": True,
        "ask": "Does a short night slow my next easy run?",
        "y": "p150_trend", "x": "sleep_vs", "controls": ["km7", "feels_c", "hour"],
        "scale": -60, "unit_x": "each hour less sleep than usual", "unit_y": "s/km",
        "worse_if": "positive",  # slower easy pace is worse
        "held": "the week's km, heat and time of day",
        "act": "After a night about an hour short, expect your easy pace to be ~{eff} s/km slower at the same heart rate. "
               "Run it by heart rate, not pace, and keep it easy rather than skipping it.",
        "act_none": "So far a short night hasn't measurably slowed your easy runs. Run the plan, by heart rate.",
    },
    {
        "id": "debt", "level": "runs", "kind": "E", "body": True,
        "ask": "Do a few short nights in a row add up?",
        "y": "p150_trend", "x": "debt3", "controls": ["km7", "feels_c"],
        "scale": 60, "unit_x": "each hour of sleep debt over 3 nights", "unit_y": "s/km",
        "worse_if": "positive", "held": "the week's km and heat",
        "act": "Sleep debt shows: each hour short over 3 nights costs ~{eff} s/km on easy runs. "
               "After 2–3 short nights, swap a hard session for easy or move it a day.",
        "act_none": "Three-night sleep debt hasn't measurably slowed your easy runs yet.",
    },
    {
        "id": "hrv", "level": "runs", "kind": "E", "body": True,
        "ask": "Is my easy run slower when HRV is below usual?",
        "y": "p150_trend", "x": "hrv_vs", "controls": ["km7", "feels_c"],
        "scale": -10, "unit_x": "HRV 10% below your usual", "unit_y": "s/km",
        "worse_if": "positive", "held": "the week's km and heat",
        "act": "When your weekly HRV is 10% under usual, easy runs come out ~{eff} s/km slower. "
               "That's a week to keep Q sessions controlled.",
        "act_none": "Your HRV trend hasn't lined up with your easy pace yet.",
    },
    {
        "id": "heat", "level": "runs", "kind": "E", "body": False,
        "ask": "How much does heat slow my easy runs?",
        "y": "p150", "x": "feels_c", "controls": ["km7", "hour", "day_n"],
        "scale": 5, "unit_x": "every 5 °C warmer (feels-like)", "unit_y": "s/km",
        "worse_if": "positive", "held": "the week's km, time of day and your fitness trend over the months",
        "act": "Every 5 °C warmer costs ~{eff} s/km at the same heart rate. On hot days, slow the easy pace by that "
               "much and trust heart rate.",
        "act_none": "Heat hasn't measurably changed your easy pace at the same heart rate.",
        "note": "Summer was hot and also early in your training, so heat and fitness are hard to pull apart until "
                "you have a warm spell later in the year.",
    },
    {
        "id": "load_rhr", "level": "days", "body": True,
        "ask": "Do big training days show up in tomorrow's resting HR?",
        "y": "rhr_vs_next", "x": "load_day", "controls": ["sleep_vs_next"],
        "scale": 100, "unit_x": "every 100 extra training load (about a hard 10 km)", "unit_y": "bpm",
        "worse_if": "positive", "held": "that night's sleep",
        "act": "Big days lift next morning's resting HR by ~{eff} bpm per 100 load. A high morning resting HR "
               "after a big day is expected; two in a row is the warning sign.",
        "act_none": "Hard days haven't measurably moved your next-morning resting HR.",
    },
]


def _rows_for(q: dict[str, Any], lab: dict[str, Any]) -> list[dict[str, Any]]:
    days = {d["date"]: d for d in lab["days"]}
    if q["level"] == "runs":
        out = []
        for r in lab["runs"]:
            if q.get("kind") and r["kind"] != q["kind"]:
                continue
            day = days.get(r["date"], {})
            out.append({**{k: v for k, v in day.items() if k not in r}, **r})
        return out
    out = []
    for d in lab["days"]:
        nxt = days.get((date.fromisoformat(d["date"]) + timedelta(days=1)).isoformat(), {})
        out.append({**d, "rhr_vs_next": nxt.get("rhr_vs"), "sleep_vs_next": nxt.get("sleep_vs")})
    return out


def answer(lab: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for q in QUESTIONS:
        if q["body"] and not lab.get("has_health"):
            continue
        rows = _rows_for(q, lab)
        m = ols(rows, q["y"], [q["x"], *q["controls"]])
        card = {"id": q["id"], "ask": q["ask"], "held": q["held"], "n": m["n"] if m else 0,
                "unit": "runs" if q["level"] == "runs" else "days"}
        if not m or m.get("too_few"):
            card.update(status="too_few", text=f"Not enough {card['unit']} yet with everything needed "
                                                f"({card['n']} so far).")
            out.append(card)
            continue
        c = m["coef"][q["x"]]
        eff, lo, hi = c["b"] * q["scale"], c["lo"] * q["scale"], c["hi"] * q["scale"]
        if q["scale"] < 0:
            lo, hi = hi, lo
        clear = lo > 0 or hi < 0
        bad = (eff > 0) == (q["worse_if"] == "positive")
        more = _more_needed(c, m["n"])
        if q.get("note"):
            card["note"] = q["note"]
        card.update(effect=round(eff, 1), lo=round(lo, 1), hi=round(hi, 1), unit_y=q["unit_y"], unit_x=q["unit_x"],
                    clear=clear, bad=bad, more=more)
        if clear and bad:
            card.update(status="clear", text=q["act"].format(eff=f"{abs(eff):.0f}"))
        elif clear:
            card.update(status="clear", text="Clear, but the opposite way to what you'd expect. Worth a look in the "
                                             "chart before acting on it.")
        else:
            unit1 = card["unit"][:-1] if more == 1 else card["unit"]
            if more is not None and more <= 150:
                lean = ("worse" if bad else "better") if q["worse_if"] else ""
                word = {"s/km": "slower" if eff > 0 else "faster", "bpm": "higher" if eff > 0 else "lower"}.get(q["unit_y"], lean)
                card.update(status="unclear", text=f"Leaning {word} (about {abs(eff):.0f} {q['unit_y']} for {q['unit_x']}), "
                                                   f"but the range still crosses zero. If it's real at this size, about "
                                                   f"{max(more, 1)} more {unit1} would settle it.")
            else:
                card.update(status="unclear", text=q["act_none"] + " The estimate is small next to the noise.")
        out.append(card)
    return out
