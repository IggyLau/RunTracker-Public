"""Sessions as blocks.

Every session is a list of blocks. A block is a count, an amount (km or
minutes) and an intensity, e.g. 4 x 1.6 km T. A whole run is just its blocks
added up: 3E + 4 x 1.6 km T + 3E.

The grader only needs the non-easy blocks (the "parts"). A session made of
easy blocks only is graded as a long run by time.
"""
from __future__ import annotations

import re
from typing import Any

ZONES = {"E": "Easy", "M": "Marathon", "T": "Threshold", "TENK": "10k pace", "I": "Intervals", "R": "Repetition"}
UNITS = ("km", "min")
EASY_S_PER_KM = 360  # a typical easy pace, used to turn km into minutes for long runs
MAX_BLOCKS = 20

Block = dict[str, Any]  # {"reps": int, "amount": float, "unit": "km"|"min", "zone": str, "rest": str}


def _num(x: float) -> str:
    return f"{x:g}"


def format_block(b: Block) -> str:
    zone = "10k" if b["zone"] == "TENK" else b["zone"]
    if b["zone"] == "E" and b["reps"] == 1:
        s = f"{_num(b['amount'])}E" if b["unit"] == "km" else f"{_num(b['amount'])} min E"
    else:
        size = f"{_num(b['amount'])} {b['unit']}"
        s = f"{b['reps']} × {size} {zone}" if b["reps"] > 1 else f"{size} {zone}"
    return s + (f", {b['rest']}" if b.get("rest") else "")


def format_blocks(blocks: list[Block]) -> str:
    return " + ".join(format_block(b) for b in blocks)


# ---------------------------------------------------------------- reading the plan text

_REPS = r"(?:(\d+)\s*[×x]\s*)?"
_AMT = r"(\d+(?:\.\d+)?)(?:[–-]\d+(?:\.\d+)?)?"
_PATTERNS = [
    # 3E, 1.5E
    (re.compile(rf"^{_AMT}\s*E$"), lambda m: (1, m[1], "km", "E")),
    # 40 min E, 100–120 min easy
    (re.compile(rf"^{_REPS}{_AMT}\s*min\s*(E|easy|I|R|T|M)\b.*$"), lambda m: (m[1] or 1, m[2], "min", m[3])),
    # 4 × 1 km T, 6 M, 2 T, 5 × 1.5 km @ 10k pace
    (re.compile(rf"^{_REPS}{_AMT}\s*(?:km)?\s*(M|T|I|R|E)$"), lambda m: (m[1] or 1, m[2], "km", m[3])),
    (re.compile(rf"^{_REPS}{_AMT}\s*km\s*@.*$"), lambda m: (m[1] or 1, m[2], "km", "TENK")),
]


def parse_text(text: str) -> tuple[str, list[Block]]:
    """'Tuesday: 2E + 4 × 1 km T, 1 min rest + 2E' -> ('Tuesday', blocks).

    Raises ValueError for a part it can't read.
    """
    note = ""
    if ":" in text.split("+")[0] and not re.match(r"^\d+:\d", text):
        note, text = (s.strip() for s in text.split(":", 1))
    text = re.sub(r"\s*\(.*?\)\s*$", "", text)  # "(Sun–Tue easy)"
    text = re.sub(r"\s*—.*$", "", text)  # "— longest run"
    blocks = []
    for part in (p.strip() for p in text.split(" + ")):
        main, _, rest = part.partition(", ")
        for rx, build in _PATTERNS:
            m = rx.match(main.strip())
            if m:
                reps, amount, unit, zone = build(m)
                zone = "E" if zone == "easy" else zone
                blocks.append({"reps": int(reps), "amount": float(amount), "unit": unit, "zone": zone, "rest": rest})
                break
        else:
            raise ValueError(f"can't read {part!r}")
    return note, blocks


# ---------------------------------------------------------------- blocks -> what the grader needs

def to_parts(blocks: list[Block]) -> list[dict[str, Any]]:
    return [{"zone": b["zone"], "reps": b["reps"], ("km" if b["unit"] == "km" else "minutes"): b["amount"]}
            for b in blocks if b["zone"] != "E"]


def total_minutes(blocks: list[Block]) -> float:
    return sum(b["reps"] * (b["amount"] if b["unit"] == "min" else b["amount"] * EASY_S_PER_KM / 60) for b in blocks)


def apply_blocks(slot: dict[str, Any], blocks: list[Block]) -> dict[str, Any]:
    """A copy of a plan slot whose session is these blocks."""
    out = {k: v for k, v in slot.items() if k not in ("parts", "min_minutes", "max_minutes")}
    out["blocks"] = blocks
    out["text"] = format_blocks(blocks)
    parts = to_parts(blocks)
    if parts:
        out["type"] = "quality"
        out["parts"] = parts
    else:
        out["type"] = "long"
        mins = round(total_minutes(blocks))
        out["min_minutes"] = out["max_minutes"] = mins
    return out


def from_form(reps: list[str], amount: list[str], unit: list[str], zone: list[str], rest: list[str]) -> list[Block]:
    """Validate the editor form. Blank rows are skipped. Raises ValueError with a readable message."""
    blocks = []
    rows = zip(reps, amount, unit, zone, rest + [""] * (len(reps) - len(rest)))
    for i, (r, a, u, z, note) in enumerate(rows, 1):
        if not (r.strip() or a.strip()):
            continue
        try:
            r_i, a_f = int(r), float(a)
        except ValueError:
            raise ValueError(f"Block {i}: count and amount must be numbers")
        if not 1 <= r_i <= 50:
            raise ValueError(f"Block {i}: count must be 1 to 50")
        if not 0 < a_f <= 300:
            raise ValueError(f"Block {i}: amount must be above 0 and at most 300")
        if u not in UNITS or z not in ZONES:
            raise ValueError(f"Block {i}: unknown unit or intensity")
        blocks.append({"reps": r_i, "amount": a_f, "unit": u, "zone": z, "rest": note.strip()[:40]})
    if not blocks:
        raise ValueError("Add at least one block")
    if len(blocks) > MAX_BLOCKS:
        raise ValueError(f"At most {MAX_BLOCKS} blocks")
    return blocks
