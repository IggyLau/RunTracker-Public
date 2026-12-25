"""Suggest an easier, a different or a harder version of a Q session.

The case: a planned session looks too easy or too hard this week. The
suggestion keeps the session's purpose (its main intensity) and changes how
much of it there is, or how it's cut into reps. The rules of thumb follow the
training intensities described in Jack Daniels' Running Formula:

- T: reps of 1-3.2 km, or one steady tempo of about 20 min, all given as
  distances; 1 min rest per 5 min of running. Guide: at most 10% of W.
- I: reps of 3-5 min (or 800-1200 m); jog a bit less than the rep time.
  Guide: at most 8% of the week's km and 10 km.
- 10k pace: 1-2 km reps with a jog about 60% of the rep time (like the plan).
- R: 200-400 m; rest 2-3x the rep time. Guide: at most 5% and 8 km.
- M: one or two steady blocks. Guide: at most 20% of the week's km, 29 km.

The anchor is the planned session's time at that intensity, not the caps:
many plans go over them on purpose, so the caps are shown as a warning only.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from .blocks import format_block

EASIER, HARDER = 0.75, 1.2
SHORT_E_KM, SHORT_E_MIN = 2.0, 10.0  # E blocks this small between reps are recoveries

MENUS: dict[str, list[tuple[float, str]]] = {
    "T": [(1.0, "km"), (1.6, "km"), (2.0, "km"), (2.4, "km"), (3.2, "km")],  # distance targets
    "I": [(0.8, "km"), (1.0, "km"), (1.2, "km"), (3, "min"), (4, "min"), (5, "min")],
    "TENK": [(1.0, "km"), (1.6, "km"), (2.0, "km")],
    "R": [(0.2, "km"), (0.4, "km")],
}
REPS = {"T": (2, 8), "I": (3, 10), "TENK": (3, 8), "R": (4, 16)}
CAP = {"T": lambda w: 0.10 * w, "I": lambda w: min(0.08 * w, 10), "TENK": lambda w: min(0.08 * w, 10),
       "R": lambda w: min(0.05 * w, 8), "M": lambda w: min(0.20 * w if w >= 64 else 0.30 * w, 29)}
NAMES = {"T": "threshold", "I": "interval", "TENK": "10k", "R": "rep", "M": "marathon"}


def _secs(b: dict, pace: float) -> float:
    each = b["amount"] * 60 if b["unit"] == "min" else b["amount"] * pace
    return b["reps"] * each


def _rest_text(seconds: float, word: str) -> str:
    seconds = 30 * round(seconds / 30)
    m, s = divmod(int(seconds), 60)
    return f"{m} min {word}" if s == 0 else f"{m}:{s:02d} {word}"


def _rest(zone: str, rep_s: float) -> str:
    if zone == "T":
        return f"{max(1, round(rep_s / 300))} min rest"
    if zone == "I":
        return _rest_text(max(60, 0.9 * rep_s), "jog")
    if zone == "TENK":
        return _rest_text(max(60, 0.6 * rep_s), "jog")
    return _rest_text(max(60, 2.5 * rep_s), "jog")  # R


def _candidates(zone: str, target_s: float, pace: float) -> list[dict]:
    """Rep structures for a zone, each sized to come close to target_s at that pace."""
    out = []
    if zone == "M":
        km = max(3.0, round(target_s / pace * 2) / 2)  # nearest 0.5 km
        out.append({"blocks": [{"reps": 1, "amount": km, "unit": "km", "zone": "M", "rest": ""}], "secs": km * pace})
        if km >= 10:
            a = round(km / 2 * 2) / 2
            out.append({"blocks": [{"reps": 1, "amount": a, "unit": "km", "zone": "M", "rest": ""},
                                   {"reps": 1, "amount": 1.5, "unit": "km", "zone": "E", "rest": ""},
                                   {"reps": 1, "amount": round((km - a) * 2) / 2, "unit": "km", "zone": "M", "rest": ""}],
                        "secs": km * pace})
        return out
    if zone == "T" and 15 * 60 <= target_s <= 25 * 60:  # a steady tempo run, as a distance
        km = max(3.0, round(target_s / pace * 2) / 2)
        out.append({"blocks": [{"reps": 1, "amount": km, "unit": "km", "zone": "T", "rest": ""}], "secs": km * pace})
    lo, hi = REPS[zone]
    for amount, unit in MENUS[zone]:
        rep_s = amount * 60 if unit == "min" else amount * pace
        reps = max(lo, min(hi, round(target_s / rep_s)))
        out.append({"blocks": [{"reps": reps, "amount": amount, "unit": unit, "zone": zone, "rest": _rest(zone, rep_s)}],
                    "secs": reps * rep_s})
    return out


def _shape(b: dict) -> tuple:
    return (b["amount"], b["unit"])


def suggest(slot: dict[str, Any], week_km: float, on: date, plan) -> dict[str, Any] | None:
    """Three options for a Q session, or None if it isn't one we can vary."""
    blocks = slot.get("blocks") or []
    if slot.get("type") == "race" or not blocks:
        return None
    pace = {z: plan.target_pace(z, on)[0] for z in ("M", "T", "TENK", "I", "R")}
    work: dict[str, float] = {}
    for b in blocks:
        if b["zone"] in pace:
            work[b["zone"]] = work.get(b["zone"], 0) + _secs(b, pace[b["zone"]])
    if not work:
        return None
    main = max(work, key=work.get)
    idx = [i for i, b in enumerate(blocks) if b["zone"] == main]
    first, last = idx[0], idx[-1]

    def is_recovery(b):
        return b["zone"] == "E" and (b["amount"] <= (SHORT_E_KM if b["unit"] == "km" else SHORT_E_MIN))

    # Keep everything outside the main work, plus long E stretches between main blocks.
    kept_mid = [b for b in blocks[first:last + 1] if b["zone"] != main and not is_recovery(b)]
    before, after = blocks[:first], blocks[last + 1:]
    original = [_shape(blocks[i]) for i in idx]

    def build(c: dict, label: str, why: str) -> dict:
        new = before + c["blocks"] + kept_mid + after
        km = c["secs"] / pace[main]
        cap = CAP[main](week_km)
        planned_km = work[main] / pace[main]
        # Warn only when an option goes past both the weekly guide and what the plan already asks for.
        return {"label": label, "why": why, "blocks": new, "text": " + ".join(format_block(b) for b in new),
                "minutes": c["secs"] / 60, "km": km, "cap": cap,
                "over": km > cap * 1.0001 and km > planned_km + 0.05}

    planned_min = work[main] / 60
    planned_km = work[main] / pace[main]

    def km_of(c):
        return c["secs"] / pace[main]

    def best(target_s: float, avoid_original: bool = False, avoid: tuple | None = None) -> dict | None:
        cands = [c for c in _candidates(main, target_s, pace[main])
                 if not (avoid_original and [_shape(b) for b in c["blocks"] if b["zone"] == main] == original)
                 and not (avoid and _shape(c["blocks"][0]) == avoid)]
        return min(cands, key=lambda c: abs(c["secs"] - target_s)) if cands else None

    out = []
    e = best(work[main] * EASIER)
    if e:
        out.append(build(e, "Easier", f"{km_of(e):.1f} km at {NAMES[main]} pace instead of {planned_km:.1f}"))
    d = best(work[main], avoid_original=True)
    if d:
        out.append(build(d, "Swap", f"About the same {km_of(d):.1f} km at {NAMES[main]} pace, cut differently"))
    h = best(work[main] * HARDER)
    if h:
        out.append(build(h, "Harder", f"{km_of(h):.1f} km at {NAMES[main]} pace instead of {planned_km:.1f}"))
    return {"zone": main, "planned_min": planned_min, "planned_km": work[main] / pace[main],
            "cap": CAP[main](week_km), "options": out}
