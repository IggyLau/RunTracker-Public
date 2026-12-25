"""Load the training plan and answer date questions about it.

The plan is a JSON file (config.PLAN_PATH, data/plan.json by default), so it can
be edited without touching code. Weeks run Monday to Sunday and count down to the
race: the highest n starts on plan["start"], which must be a Monday. Each slot also gets "blocks" (see blocks.py) read
from its text, for display and editing.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from ...core import config
from .blocks import apply_blocks, parse_text


@dataclass
class Week:
    n: int
    start: date
    km: float
    slots: list[dict[str, Any]]

    @property
    def end(self) -> date:
        return self.start + timedelta(days=6)

    def contains(self, d: date) -> bool:
        return self.start <= d <= self.end

    @property
    def days(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range(7)]

    def slot(self, slot_id: str) -> dict[str, Any] | None:
        return next((s for s in self.slots if s["id"] == slot_id), None)


def _with_blocks(slot: dict[str, Any]) -> dict[str, Any]:
    slot = dict(slot)
    if slot.get("type") != "race" and "text" in slot:
        try:
            slot["note"], slot["blocks"] = parse_text(slot["text"])
        except ValueError:
            slot["note"], slot["blocks"] = slot["text"], []
    return slot


class Plan:
    def __init__(self, raw: dict[str, Any]):
        self.raw = raw
        self.name: str = raw["name"]
        self.start = date.fromisoformat(raw["start"])
        if self.start.weekday() != 0:
            raise ValueError("plan start must be a Monday")
        self.race_date = date.fromisoformat(raw["race_date"])
        self.paces = raw["paces"]
        self.easy_max_minutes: float = raw.get("easy", {}).get("max_minutes", 60)
        first_n = max(w["n"] for w in raw["weeks"])
        self.weeks = [
            Week(
                n=w["n"],
                start=self.start + timedelta(weeks=first_n - w["n"]),
                km=w["km"],
                slots=[_with_blocks(s) for s in w["slots"]],
            )
            for w in raw["weeks"]
        ]

    def apply_edits(self, edits: dict[str, list[dict[str, Any]]]) -> "Plan":
        """Replace sessions edited in the app. Keys are "<week n>:<slot id>"."""
        def norm(blocks):  # saving without changing anything isn't an edit
            return [(b.get("reps"), float(b.get("amount") or 0), b.get("unit"), b.get("zone"), b.get("rest") or "")
                    for b in blocks]

        for w in self.weeks:
            out = []
            for s in w.slots:
                blocks = edits.get(f"{w.n}:{s['id']}")
                if blocks is None or norm(blocks) == norm(s.get("blocks", [])):
                    out.append(s)
                else:
                    out.append(apply_blocks(s, blocks) | {"note": "", "edited": True})
            w.slots = out
        return self

    def is_race_week(self, w: Week) -> bool:
        return w.contains(self.race_date)

    @classmethod
    def load(cls, path: Path | str | None = None) -> "Plan":
        with open(path or config.PLAN_PATH, encoding="utf-8") as f:
            return cls(json.load(f))

    def week_for(self, d: date) -> Week | None:
        for w in self.weeks:
            if w.contains(d):
                return w
        return None

    def target_pace(self, zone: str, on: date) -> tuple[float, float]:
        """Return (target seconds per km, tolerance seconds) for a zone on a date."""
        if zone == "M":
            target = self.paces["M"][0]["target"]
            for step in self.paces["M"]:
                if on >= date.fromisoformat(step["from"]):
                    target = step["target"]
            return float(target), float(self.paces.get("M_tol", 8))
        z = self.paces[zone]
        return float(z["target"]), float(z["tol"])
