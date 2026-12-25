"""LabQuery: the small JSON language a language model uses to set up the Lab.

A question in plain English ("does a short night slow my next easy run?") is turned
into one LabQuery by a model, then `to_state()` checks it against the real metric
lists and turns it into the Lab page's own state (the same object the built-in
questions and the address bar use). The model never sees or produces data: it only
picks which chart to draw. The page does the statistics, as it always has.

LabQuery v1 (every field is always present; unused ones are null):

  note      one short sentence: what the chart will show, or why it can't be answered
  status    "ok" | "cannot_answer"
  level     "runs" (one dot per run) | "minutes" (one dot per steady minute) | "days"
  x, y      metric keys valid for that level (see CATALOG). y is the outcome.
  runs      "all" | "easy" | "hard"   (ignored for days)
  lag       whole days, -3..3, positive = later, the same way on every level.
            runs: body data from N days after the run (0 = the night before / morning
            of the run, 1 = the night after, -1 = a day earlier). days: y is measured
            N days after x. minutes: always 0. (The page itself counts runs-level lag
            the other way round; to_state() flips it.)
  view      "scatter" (is there a trend?) | "curve" (find a sweet spot) |
            "matrix" (every pair at once)
  hold      null, or {"metric": key, "min": n, "max": n}: only keep points where that
            metric is in range. Pace metrics accept "m:ss" strings per km.
  color     "run_type" (easy vs hard) | "none"
  outliers  "drop" | "keep"
  from, to  "YYYY-MM-DD" or null
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from .metrics import BYDATE_METRICS, DAY_METRICS, MINUTE_METRICS, RUN_METRICS

VERSION = 1
LEVELS = ("runs", "minutes", "days")
VIEWS = ("scatter", "curve", "matrix")
RUN_FILTER = {"all": "all", "easy": "E", "hard": "Q"}
PACE_KEYS = {"pace", "p150", "p150_trend"}  # seconds per km

CATALOG: dict[str, list[tuple]] = {
    "runs": RUN_METRICS + BYDATE_METRICS,
    "minutes": MINUTE_METRICS,
    "days": DAY_METRICS,
}
KEYS = {lvl: [m[0] for m in ms] for lvl, ms in CATALOG.items()}
ALL_KEYS = sorted({k for ks in KEYS.values() for k in ks})


class QueryError(ValueError):
    """The model's answer can't be used as it is."""


# ------------------------------------------------------------------ JSON schema
def schema() -> dict[str, Any]:
    """JSON schema for constrained decoding (Ollama `format`, OpenAI `json_schema`).
    It guarantees the shape and that every metric key exists somewhere; to_state()
    then checks the key belongs to the chosen level."""
    key = {"type": ["string", "null"], "enum": ALL_KEYS + [None]}
    num = {"type": ["number", "string", "null"]}
    return {
        "type": "object",
        "properties": {
            "note": {"type": "string"},
            "status": {"type": "string", "enum": ["ok", "cannot_answer"]},
            "level": {"type": ["string", "null"], "enum": list(LEVELS) + [None]},
            "x": key,
            "y": key,
            "runs": {"type": ["string", "null"], "enum": list(RUN_FILTER) + [None]},
            "lag": {"type": ["integer", "null"]},
            "view": {"type": ["string", "null"], "enum": list(VIEWS) + [None]},
            "hold": {"anyOf": [{"type": "null"}, {
                "type": "object",
                "properties": {"metric": {"type": "string", "enum": ALL_KEYS}, "min": num, "max": num},
                "required": ["metric", "min", "max"]}]},
            "color": {"type": ["string", "null"], "enum": ["run_type", "none", None]},
            "outliers": {"type": ["string", "null"], "enum": ["drop", "keep", None]},
            "from": {"type": ["string", "null"]},
            "to": {"type": ["string", "null"]},
        },
        "required": ["note", "status", "level", "x", "y", "runs", "lag", "view", "hold", "color",
                     "outliers", "from", "to"],
    }


# ------------------------------------------------------------------ checking
def _pace(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().lower().removesuffix("/km").strip()
    m = re.fullmatch(r"(\d{1,2}):([0-5]\d)", s)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    try:
        return float(s)
    except ValueError:
        raise QueryError(f"not a number or m:ss pace: {v!r}") from None


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, (int, float)):
        return v
    try:
        return float(str(v).strip())
    except ValueError:
        raise QueryError(f"not a number: {v!r}") from None


def _day(v: Any) -> str | None:
    if v in (None, ""):
        return None
    try:
        return date.fromisoformat(str(v)).isoformat()
    except ValueError:
        raise QueryError(f"not a date: {v!r}") from None


def parse(text: str) -> dict[str, Any]:
    """Model output → dict. Tolerates ```json fences some models add."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        q = json.loads(t)
    except json.JSONDecodeError as e:
        raise QueryError(f"not JSON: {e}") from None
    if not isinstance(q, dict):
        raise QueryError("not a JSON object")
    return q


def to_state(q: dict[str, Any]) -> dict[str, Any]:
    """Check a LabQuery and turn it into the Lab page's state object.

    Returns {"status": "ok", "state": {...}, "note": str, "fixes": [...]} or
    {"status": "cannot_answer", "note": str}. Small slips are fixed and listed in
    "fixes"; anything that would draw the wrong chart raises QueryError."""
    note = str(q.get("note") or "")[:300]
    if q.get("status") == "cannot_answer":
        return {"status": "cannot_answer", "note": note}
    if q.get("status") != "ok":
        raise QueryError("status must be ok or cannot_answer")
    fixes: list[str] = []
    level = q.get("level")
    if level not in LEVELS:
        raise QueryError(f"unknown level {level!r}")
    keys = KEYS[level]
    view = q.get("view") or "scatter"
    if view not in VIEWS:
        raise QueryError(f"unknown view {view!r}")
    x, y = q.get("x"), q.get("y")
    for name, k in (("x", x), ("y", y)):
        if k not in keys:
            raise QueryError(f"{name}={k!r} is not a {level} metric")
    if x == y and view != "matrix":
        raise QueryError("x and y are the same metric")

    runs = q.get("runs") or "all"
    if runs not in RUN_FILTER:
        raise QueryError(f"unknown runs filter {runs!r}")
    if level == "days" and runs != "all":
        runs = "all"
        fixes.append("days level has no run filter")

    lag = q.get("lag") or 0
    if not isinstance(lag, int) or isinstance(lag, bool):
        raise QueryError("lag must be a whole number of days")
    if level == "minutes" and lag:
        lag = 0
        fixes.append("minutes level has no lag")
    if not -3 <= lag <= 3:
        lag = max(-3, min(3, lag))
        fixes.append("lag limited to -3..3 days")

    h, hlo, hhi = "none", None, None
    hold = q.get("hold")
    if hold:
        h = hold.get("metric")
        if h not in keys:
            raise QueryError(f"hold metric {h!r} is not a {level} metric")
        conv = _pace if h in PACE_KEYS else _num
        hlo, hhi = conv(hold.get("min")), conv(hold.get("max"))
        if hlo is not None and hhi is not None and hlo > hhi:
            hlo, hhi = hhi, hlo
            fixes.append("hold range was upside down")
        if hlo is None and hhi is None:
            h = "none"
            fixes.append("hold had no range, dropped")

    color = q.get("color") or ("none" if level == "days" else "run_type")
    c = "kind" if color == "run_type" else "none"
    if level == "days" and c == "kind":
        c = "none"
        fixes.append("days level can't colour by run type")

    frm, to = _day(q.get("from")), _day(q.get("to"))
    if frm and to and frm > to:
        frm, to = to, frm
        fixes.append("dates were swapped")

    page_lag = -lag if level == "runs" else lag  # the page counts "days before the run"
    state = {"level": level, "x": x, "y": y, "kind": RUN_FILTER[runs], "lag": page_lag, "view": view,
             "h": h, "hlo": hlo, "hhi": hhi, "c": c, "trim": q.get("outliers") != "keep",
             "from": frm, "to": to}
    return {"status": "ok", "state": state, "note": note, "fixes": fixes}


# ------------------------------------------------------------------ prompt
EXAMPLES: list[tuple[str, dict[str, Any]]] = [
    ("Does a short night slow my next easy run?",
     {"note": "Easy runs: last night's sleep vs usual against easy pace vs your trend, as a curve.",
      "status": "ok", "level": "runs", "x": "sleep_vs", "y": "p150_trend", "runs": "easy", "lag": 0,
      "view": "curve", "hold": None, "color": "none", "outliers": "drop", "from": None, "to": None}),
    ("How much does heat slow me down?",
     {"note": "Easy runs: feels-like temperature against easy pace at 150 bpm.",
      "status": "ok", "level": "runs", "x": "feels_c", "y": "p150", "runs": "easy", "lag": 0,
      "view": "scatter", "hold": None, "color": "none", "outliers": "drop", "from": None, "to": None}),
    ("Do big weeks drag my HRV below usual?",
     {"note": "Days: fatigue (1-week load) against HRV vs usual the next day.",
      "status": "ok", "level": "days", "x": "fatigue", "y": "hrv_vs", "runs": "all", "lag": 1,
      "view": "scatter", "hold": None, "color": "none", "outliers": "drop", "from": None, "to": None}),
    ("Does running late cost me sleep?",
     {"note": "All runs: start time against sleep the night after the run, outliers kept.",
      "status": "ok", "level": "runs", "x": "hour", "y": "sleep_min", "runs": "all", "lag": 1,
      "view": "curve", "hold": None, "color": "run_type", "outliers": "keep", "from": None, "to": None}),
    ("Which cadence keeps my heart rate lowest at 5:15-5:45?",
     {"note": "Steady easy minutes at 5:15-5:45/km: cadence against heart rate, as a curve.",
      "status": "ok", "level": "minutes", "x": "cad", "y": "hr", "runs": "easy", "lag": 0,
      "view": "curve", "hold": {"metric": "pace", "min": "5:15", "max": "5:45"}, "color": "run_type",
      "outliers": "drop", "from": None, "to": None}),
    ("Do long runs make my heart rate drift?",
     {"note": "All runs: duration against HR drift.",
      "status": "ok", "level": "runs", "x": "minutes", "y": "drift", "runs": "all", "lag": 0,
      "view": "scatter", "hold": None, "color": "run_type", "outliers": "drop", "from": None, "to": None}),
    ("What's linked with what in my sleep and training since September?",
     {"note": "Days since Sep 1: every pair of day metrics at once.",
      "status": "ok", "level": "days", "x": "km7", "y": "sleep_min", "runs": "all", "lag": 0,
      "view": "matrix", "hold": None, "color": "none", "outliers": "drop", "from": "2026-09-01", "to": None}),
    ("Does coffee make me faster?",
     {"note": "The app doesn't track caffeine, so this can't be answered.",
      "status": "cannot_answer", "level": None, "x": None, "y": None, "runs": None, "lag": None,
      "view": None, "hold": None, "color": None, "outliers": None, "from": None, "to": None}),
]


def _catalog_text() -> str:
    out = []
    for lvl, title in (("runs", "level runs: one row per run (run metrics, plus body metrics joined by date)"),
                       ("minutes", "level minutes: one row per steady minute of running"),
                       ("days", "level days: one row per day (body metrics and that day's training)")):
        out.append(title)
        for key, label, unit, _better, desc in CATALOG[lvl]:
            first = desc.split(". ")[0].rstrip(".")
            out.append(f"  {key}: {label}{f' [{unit}]' if unit else ''}. {first}.")
    return "\n".join(out)


def system_prompt(today: date | None = None) -> str:
    today = today or date.today()
    ex = "\n\n".join(f"Question: {q}\nAnswer: {json.dumps(a, ensure_ascii=False)}" for q, a in EXAMPLES)
    return f"""You set up a running-data explorer called the Lab. You turn the user's question into one LabQuery JSON object. You never see the data and never answer with numbers; the Lab draws the chart and does the statistics.

Today is {today.isoformat()}.

LabQuery fields:
- note: one short sentence saying what the chart shows (or why it can't be answered). Write it first.
- status: "ok", or "cannot_answer" when no metric below can measure what is asked (then every other field is null).
- level: "runs", "minutes" or "days". Pick the level whose metric list has both things the question compares.
  Use minutes for questions within a run or at a given pace (cadence, stride, heart rate, grade, minutes into the run).
  Use days for day-to-day body questions (sleep, HRV, resting HR, training load of a day or week) with no single run.
- x: the cause or thing you change. y: the outcome. Both must be keys from the chosen level's list.
- runs: "easy" for questions about easy runs, fitness or how a run felt; "hard" for hard sessions; otherwise "all". Days level: "all".
- lag: whole days from -3 to 3. Positive means later.
  Level runs: which day's body data joins each run. 0 = the night before / morning of the run (does sleep or HRV affect the run). 1 = the night after the run / next morning (does the run affect sleep, HRV or resting HR). 2 = two days after the run.
  Level days: y is measured lag days after x. Training today affects tonight's sleep, which is the next day's sleep_min, so use lag 1.
  Level minutes: 0.
- view: "scatter" to see if one goes up or down with the other; "curve" to find a best value or sweet spot; "matrix" when asked what is linked with what, or what affects something most.
- hold: null, or {{"metric": key, "min": value, "max": value}} to compare like with like (for example "at the same pace", "at 5:00/km"). Pace values may be "m:ss" per km. Use a range of about ±10 s around a single pace.
- color: "run_type" to colour easy vs hard runs (runs and minutes only), else "none".
- outliers: "drop" normally; "keep" when the extremes are the point (very short nights, very late runs).
- from, to: "YYYY-MM-DD" when the question names a period, else null.

Rules:
- Only use keys from the lists below, exactly as written. Never invent a key.
- If the question is about something none of the metrics measure (shoes, food, caffeine, alcohol, weight, mood, weather other than heat and humidity), answer status "cannot_answer". Don't substitute a different question.

Useful metric choices:
- "hard day", "hard workout", "intervals" on the days level: hard_day (0/1) or load_day. On the runs level: runs "hard".
- "Chance", "probability", "how often" or "whether" I run: level days, y ran_day (0/1), view "curve" (the curve shows the chance). "The next day" means lag 1.
- Slowing down or fading within a run: level minutes, x t, y pace. Heart rate rising within a run: x t, y hr.
- "Easy pace vs your trend" (p150_trend) is the best outcome for "does X make my run better or worse", because it removes the fitness trend.
- "Easy pace at 150 bpm" (p150) measures fitness on a run. "pace" is raw speed.
- Body metrics "vs your usual" (sleep_vs, debt3, hrv_vs, rhr_vs) compare with your own normal.

Metrics:
{_catalog_text()}

Examples:

{ex}

Answer with the JSON object only."""
