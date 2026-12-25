"""Grade runs against the plan.

Pipeline for one activity:
  1. pieces  — a list of (seconds, metres) chunks. Built from Garmin laps when
               they are meaningful (manual laps / structured workouts), or from
               5-second stream chunks (pauses removed) when the watch only
               auto-lapped every 1 km / 1 mile or not at all.
  2. blocks  — each piece is labelled with the zone a plan slot asks for
               (e.g. T, M) or E, using a rolling average of pace around it.
               The window depends on the zone: ~3 min for steady M running,
               30 s for reps. Consecutive labels are merged and short non-E
               blips are dropped.
  3. grade   — total distance/time and average pace per zone versus the plan.

Matching a week: each Q slot is scored against every run that week and the
best pairs are taken greedily; the race slot takes the run on the race date;
everything else is an easy run.

All functions are pure (no I/O) so they are easy to test.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ...core.db import RUN_TYPES
from .plan import Plan, Week

Piece = tuple[float, float]  # (seconds, metres)

MIN_BLOCK_S = {"R": 35.0}  # minimum duration for a non-E block to count
DEFAULT_MIN_BLOCK_S = 45.0
# Rolling-average window per zone (seconds). Long for steady M so hills and
# GPS noise don't chop it up; short for reps so their edges stay sharp.
SMOOTH_S = {"M": 180.0, "T": 30.0, "TENK": 30.0, "I": 30.0, "R": 15.0}
DEFAULT_SMOOTH_S = 30.0
STREAM_STEP_S = 5.0
PAUSE_GAP_S = 15.0  # a gap between stream samples longer than this is a paused watch
E_MARGIN_S = 25.0  # slower than the slowest planned zone + this = easy/recovery


# ---------------------------------------------------------------- pieces

def is_autolap(laps: list[dict[str, Any]]) -> bool:
    """True when every lap but the last is ~1 km or ~1 mile (watch auto-lap)."""
    if len(laps) < 2:
        return True
    body = [l["distance"] for l in laps[:-1]]
    return all(980 <= d <= 1020 for d in body) or all(1590 <= d <= 1630 for d in body)


def pieces_from_laps(laps: list[dict[str, Any]]) -> list[Piece]:
    return [(float(l.get("moving_time") or l.get("elapsed_time") or 0), float(l.get("distance") or 0)) for l in laps]


def _running_time(time_s: list[float]) -> list[float]:
    """Clock time with pauses (gaps over PAUSE_GAP_S) taken out."""
    run_t = [0.0]
    for a, b in zip(time_s, time_s[1:]):
        gap = b - a
        run_t.append(run_t[-1] + (0.0 if gap > PAUSE_GAP_S else max(gap, 0.0)))
    return run_t


def series_from_streams(time_s: list[float], values: list[float | None],
                        step_s: float = STREAM_STEP_S) -> list[float | None]:
    """A stream such as heart rate on the same grid as pieces_from_streams:
    one value per piece (the value at the middle of the piece)."""
    known = [(t, v) for t, v in zip(_running_time(time_s), values) if v is not None]
    if len(time_s) < 2 or len(time_s) != len(values) or not known:
        return []
    ts = [t for t, _ in known]
    end = _running_time(time_s)[-1]
    mids, x = [], step_s
    while x <= end:
        mids.append(x - step_s / 2)
        x += step_s
    if end - (x - step_s) > 0:
        mids.append((x - step_s + end) / 2)
    out = []
    for m in mids:
        i = bisect.bisect_left(ts, m)
        if i == 0:
            out.append(known[0][1])
        elif i == len(ts):
            out.append(known[-1][1])
        else:
            (t0, v0), (t1, v1) = known[i - 1], known[i]
            out.append(v0 + (v1 - v0) * ((m - t0) / (t1 - t0) if t1 > t0 else 0))
    return [round(v, 1) for v in out]


def pieces_from_streams(time_s: list[float], dist_m: list[float], step_s: float = STREAM_STEP_S) -> list[Piece]:
    """Resample time/distance streams onto an even step_s grid.

    Watches record every 1-6 s ("smart recording"), so distance is
    interpolated. Gaps longer than PAUSE_GAP_S are a paused watch and are
    left out of the time.
    """
    out: list[Piece] = []
    if len(time_s) < 2 or len(time_s) != len(dist_m):
        return out
    run_t = _running_time(time_s)
    j, prev_d, x = 0, dist_m[0], step_s
    while x <= run_t[-1]:
        while run_t[j + 1] < x:
            j += 1
        span = run_t[j + 1] - run_t[j]
        f = (x - run_t[j]) / span if span > 0 else 1.0
        d = dist_m[j] + f * (dist_m[j + 1] - dist_m[j])
        out.append((step_s, max(0.0, d - prev_d)))
        prev_d, x = d, x + step_s
    tail = run_t[-1] - (x - step_s)
    if tail > 0:
        out.append((tail, max(0.0, dist_m[-1] - prev_d)))
    return out


def build_pieces(detail: dict[str, Any], streams: dict[str, Any] | None) -> tuple[list[Piece], str]:
    """Choose the best source of pieces for an activity. Returns (pieces, source)."""
    laps = detail.get("laps") or []
    if laps and not is_autolap(laps):
        return pieces_from_laps(laps), "laps"
    if streams and streams.get("time") and streams.get("distance"):
        return pieces_from_streams(streams["time"]["data"], streams["distance"]["data"]), "streams"
    if laps:
        return pieces_from_laps(laps), "autolaps"
    return [(float(detail.get("moving_time", 0)), float(detail.get("distance", 0)))], "summary"


# ---------------------------------------------------------------- blocks

def pace_of(seconds: float, metres: float) -> float:
    return seconds / (metres / 1000.0) if metres > 0 else math.inf


@dataclass
class Block:
    zone: str
    seconds: float
    metres: float

    @property
    def pace(self) -> float:
        return pace_of(self.seconds, self.metres)


def classify(pace: float, targets: dict[str, float]) -> str:
    """Nearest planned zone, or E when clearly slower than all of them."""
    slowest = max(targets.values())
    if pace > slowest + E_MARGIN_S:
        return "E"
    return min(targets, key=lambda z: abs(targets[z] - pace))


def _smoothed_paces(pieces: list[Piece], window_s: float) -> list[float]:
    """Average pace of the pieces whose centres lie within +-window_s/2 of each piece's centre."""
    centres, cs, cm, t = [], [0.0], [0.0], 0.0
    for s, m in pieces:
        centres.append(t + s / 2)
        t += s
        cs.append(cs[-1] + s)
        cm.append(cm[-1] + m)
    out = []
    for c in centres:
        lo = bisect.bisect_left(centres, c - window_s / 2)
        hi = bisect.bisect_right(centres, c + window_s / 2)
        out.append(pace_of(cs[hi] - cs[lo], cm[hi] - cm[lo]))
    return out


def label_pieces(pieces: list[Piece], targets: dict[str, float]) -> list[str]:
    """Zone label per piece. Each window's label is trusted only for zones that
    use that window; the longest window is the fallback (and decides E)."""
    windows = sorted({SMOOTH_S.get(z, DEFAULT_SMOOTH_S) for z in targets}, reverse=True)
    by_window = {w: [classify(p, targets) for p in _smoothed_paces(pieces, w)] for w in windows}
    labels = []
    for i in range(len(pieces)):
        label = by_window[windows[0]][i]
        for w in windows[1:]:  # shorter windows win for their own (faster) zones
            z = by_window[w][i]
            if z != "E" and SMOOTH_S.get(z, DEFAULT_SMOOTH_S) == w:
                label = z
        labels.append(label)
    # smoothing blurs a rep's edges; grow each block back out while the raw
    # pace of the next piece still belongs to that zone
    raw = [classify(pace_of(s, m), targets) for s, m in pieces]
    changed = True
    while changed:
        changed = False
        for i in range(len(labels)):
            if labels[i] != "E":
                continue
            for j in (i - 1, i + 1):
                if 0 <= j < len(labels) and labels[j] != "E" and raw[i] == labels[j]:
                    labels[i] = labels[j]
                    changed = True
                    break
    return labels


def to_blocks(pieces: list[Piece], targets: dict[str, float]) -> list[Block]:
    pieces = [p for p in pieces if p[0] > 0]
    raw: list[Block] = []
    for (s, m), z in zip(pieces, label_pieces(pieces, targets)):
        if raw and raw[-1].zone == z:
            raw[-1].seconds += s
            raw[-1].metres += m
        else:
            raw.append(Block(z, s, m))
    # blips (a stride, a GPS spike, a surge inside an M block) shorter than the
    # minimum join the block around them when both neighbours agree, else become E
    for i, b in enumerate(raw):
        if b.zone != "E" and b.seconds < MIN_BLOCK_S.get(b.zone, DEFAULT_MIN_BLOCK_S):
            prev, nxt = (raw[i - 1].zone if i else None), (raw[i + 1].zone if i + 1 < len(raw) else None)
            b.zone = prev if prev == nxt and prev not in (None, "E") else "E"
    merged: list[Block] = []
    for b in raw:
        if merged and merged[-1].zone == b.zone:
            merged[-1].seconds += b.seconds
            merged[-1].metres += b.metres
        else:
            merged.append(Block(b.zone, b.seconds, b.metres))
    return merged


# ---------------------------------------------------------------- grading

@dataclass
class ZoneResult:
    zone: str
    planned_reps: int
    planned_km: float | None
    planned_minutes: float | None
    reps: int
    km: float
    minutes: float
    pace: float
    target: float
    tol: float
    status: str  # ok | short | slow | fast | missing
    notes: list[str] = field(default_factory=list)


@dataclass
class SlotResult:
    slot_id: str
    activity_id: int | None
    status: str  # done | partial | missed | pending
    score: float
    zones: list[ZoneResult] = field(default_factory=list)
    summary: str = ""
    manual: bool = False  # set by hand, not by automatic matching


def fmt_pace(sec_per_km: float) -> str:
    if not math.isfinite(sec_per_km):
        return "–"
    m, s = divmod(int(round(sec_per_km)), 60)
    return f"{m}:{s:02d}"


def grade_quality(slot: dict[str, Any], pieces: list[Piece], on: date, plan: Plan) -> SlotResult:
    zones = sorted({p["zone"] for p in slot["parts"]})
    targets = {z: plan.target_pace(z, on)[0] for z in zones}
    blocks = to_blocks(pieces, targets)
    results: list[ZoneResult] = []
    found = 0.0
    for z in zones:
        parts = [p for p in slot["parts"] if p["zone"] == z]
        reps = sum(p["reps"] for p in parts)
        target, tol = plan.target_pace(z, on)
        by_time = all("minutes" in p for p in parts)
        planned_km = None if by_time else sum(p["reps"] * p["km"] for p in parts)
        planned_min = sum(p["reps"] * p["minutes"] for p in parts) if by_time else None
        zb = [b for b in blocks if b.zone == z]
        secs = sum(b.seconds for b in zb)
        metres = sum(b.metres for b in zb)
        pace = pace_of(secs, metres)
        ratio = (secs / 60 / planned_min) if by_time else (metres / 1000 / planned_km)
        notes: list[str] = []
        if not zb:
            status = "missing"
        elif ratio < 0.85:
            status = "short"
            notes.append(f"{ratio:.0%} of planned volume")
        elif pace > target + tol:
            status = "slow"
            notes.append(f"{fmt_pace(pace)} vs {fmt_pace(target)} target")
        elif pace < target - 2 * tol:
            status = "fast"
            notes.append(f"{fmt_pace(pace)} is faster than {fmt_pace(target)}; faster is not better")
        else:
            status = "ok"
        if zb and len(zb) != reps:
            notes.append(f"{len(zb)} block(s) detected vs {reps} planned reps")
        found += min(ratio, 1.0) if zb else 0.0
        results.append(ZoneResult(z, reps, planned_km, planned_min, len(zb), metres / 1000, secs / 60, pace, target, tol, status, notes))
    score = found / len(zones) if zones else 0.0
    if results and all(r.status == "ok" for r in results):
        status = "done"
    elif any(r.status != "missing" for r in results):
        status = "partial"
    else:
        status = "missed"
    summary = "; ".join(
        f"{r.zone} {r.km:.1f} km @ {fmt_pace(r.pace)} ({r.status})" if r.status != "missing" else f"{r.zone} not found"
        for r in results
    )
    return SlotResult(slot["id"], None, status, score, results, summary)


def grade_long(slot: dict[str, Any], act: dict[str, Any], plan: Plan) -> SlotResult:
    minutes = act["moving_time"] / 60
    lo, hi = slot["min_minutes"], slot["max_minutes"]
    score = min(minutes / lo, 1.0)
    pace = pace_of(act["moving_time"], act["distance"])
    notes = []
    if minutes < 0.9 * lo:
        status = "partial"
        notes.append(f"{minutes:.0f} of {lo} min")
    else:
        status = "done"
    if minutes > hi * 1.1:
        notes.append(f"{minutes:.0f} min is longer than the {hi} min cap")
    if pace < plan.paces["E"]["fast_limit"]:
        notes.append(f"{fmt_pace(pace)}/km is quicker than easy")
    summary = f"{act['distance']/1000:.1f} km in {minutes:.0f} min @ {fmt_pace(pace)}" + (" · " + "; ".join(notes) if notes else "")
    return SlotResult(slot["id"], act["id"], status, score, [], summary)


# ---------------------------------------------------------------- VDOT

def vdot(distance_m: float, seconds: float) -> float:
    """Daniels–Gilbert VDOT from a race performance."""
    t = seconds / 60.0
    v = distance_m / t
    vo2 = -4.60 + 0.182258 * v + 0.000104 * v * v
    pct = 0.8 + 0.1894393 * math.exp(-0.012778 * t) + 0.2989558 * math.exp(-0.1932605 * t)
    return vo2 / pct


# ---------------------------------------------------------------- week matching

@dataclass
class WeekResult:
    week: Week
    slots: list[tuple[dict[str, Any], SlotResult]]
    easy: list[dict[str, Any]]
    km: float
    status: str  # past | current | future


def act_date(act: dict[str, Any]) -> date:
    return date.fromisoformat(act["start_date_local"][:10])


def grade_race(slot: dict[str, Any], a: dict[str, Any]) -> SlotResult:
    secs = int(a.get("elapsed_time") or a["moving_time"])  # races use the clock time
    v = vdot(a["distance"], secs)
    pace = pace_of(secs, a["distance"])
    h, rem = divmod(secs, 3600)
    mm, ss = divmod(rem, 60)
    clock = f"{h}:{mm:02d}:{ss:02d}" if h else f"{mm}:{ss:02d}"
    return SlotResult(slot["id"], a["id"], "done", 1.0, [],
                      f"{a['distance']/1000:.2f} km in {clock} @ {fmt_pace(pace)} · VDOT {v:.1f}")


def grade_slot(slot: dict[str, Any], a: dict[str, Any], plan: Plan) -> SlotResult:
    if slot["type"] == "race":
        r = grade_race(slot, a)
    elif slot["type"] == "quality":
        r = grade_quality(slot, [tuple(p) for p in a["pieces"]], act_date(a), plan)
    else:
        r = grade_long(slot, a, plan)
    r.activity_id = a["id"]
    return r


def match_week(week: Week, acts: list[dict[str, Any]], plan: Plan, today: date,
               assign: dict[int, str] | None = None) -> WeekResult:
    """acts: activity summaries with keys id, start_date_local, distance,
    moving_time, sport_type, workout_type, pieces (list of [s, m]).
    assign: runs set by hand, {run id: slot id or "easy"}. These are placed
    first; automatic matching fills the rest."""
    runs = [a for a in acts if a.get("sport_type", a.get("type")) in RUN_TYPES and week.contains(act_date(a))]
    runs.sort(key=lambda a: a["start_date_local"])
    taken: set[int] = set()
    out: dict[int, SlotResult] = {}
    manual: set[int] = set()

    # runs set by hand
    for a in runs:
        want = (assign or {}).get(a["id"])
        if want == "easy":
            taken.add(a["id"])
            continue
        i = next((i for i, s in enumerate(week.slots) if s["id"] == want), None)
        if i is not None and i not in out:
            out[i] = grade_slot(week.slots[i], a, plan)
            taken.add(a["id"])
            manual.add(i)

    # race slots: the longest run on the race date
    for i, slot in enumerate(week.slots):
        if slot["type"] != "race" or i in out:
            continue
        d = date.fromisoformat(slot["date"])
        cands = [a for a in runs if act_date(a) == d and a["id"] not in taken
                 and a["distance"] >= 0.9 * slot["km"] * 1000]
        if cands:
            a = max(cands, key=lambda x: x["distance"])
            taken.add(a["id"])
            out[i] = grade_race(slot, a)

    # score every (Q slot, run) pair, then assign greedily by score
    pairs: list[tuple[float, int, dict[str, Any], SlotResult]] = []
    for i, slot in enumerate(week.slots):
        if slot["type"] == "race" or i in out:
            continue
        for a in runs:
            if a["id"] in taken:
                continue
            if slot["type"] == "quality":
                r = grade_quality(slot, [tuple(p) for p in a["pieces"]], act_date(a), plan)
                bonus = 0.05 if a.get("workout_type") == 3 else 0.0
            else:  # long easy run
                r = grade_long(slot, a, plan)
                bonus = 0.05 if a.get("workout_type") == 2 else 0.0
                # a long run must be the long-ish one, and not a workout
                if a["moving_time"] / 60 < 0.7 * slot["min_minutes"]:
                    continue
            r.activity_id = a["id"]
            pairs.append((r.score + bonus, i, a, r))
    pairs.sort(key=lambda x: -x[0])
    for score, i, a, r in pairs:
        if i in out or a["id"] in taken or score < 0.35:
            continue
        out[i] = r
        taken.add(a["id"])

    week_over = today > week.end
    results = []
    for i, slot in enumerate(week.slots):
        if i in out:
            results.append((slot, out[i]))
        else:
            past_date = slot.get("date") and date.fromisoformat(slot["date"]) < today
            st = "missed" if (week_over or past_date) else "pending"
            results.append((slot, SlotResult(slot["id"], None, st, 0.0, [], "")))

    for i in manual:
        out[i].manual = True

    easy = []
    for a in runs:
        if a["id"] in taken and (assign or {}).get(a["id"]) != "easy":
            continue
        minutes = a["moving_time"] / 60
        pace = pace_of(a["moving_time"], a["distance"])
        flags = []
        if minutes > plan.easy_max_minutes + 5:
            flags.append(f"over {plan.easy_max_minutes:.0f} min")
        if pace < plan.paces["E"]["fast_limit"]:
            flags.append("quicker than easy")
        easy.append({"id": a["id"], "date": act_date(a).isoformat(), "km": a["distance"] / 1000,
                     "minutes": minutes, "pace": fmt_pace(pace), "flags": flags, "name": a.get("name", "")})

    km = sum(a["distance"] for a in runs) / 1000
    status = "past" if week_over else ("current" if week.contains(today) else "future")
    return WeekResult(week, results, easy, km, status)


# ---------------------------------------------------------------- progress

EASY_PER_WEEK = 5


def week_left(w: WeekResult) -> dict[str, Any]:
    """What's still to do in a week: open Q sessions, km to go, easy runs left."""
    open_slots = [slot for slot, r in w.slots if r.status == "pending"]
    return {
        "slots": open_slots,
        "km": max(0.0, (w.week.km or 0) - w.km),
        "easy": max(0, EASY_PER_WEEK - len(w.easy)),
    }


def plan_progress(weeks: list[WeekResult], race_day: date, today: date) -> dict[str, Any]:
    """Totals across the plan so far (past weeks plus the current one)."""
    so_far = [w for w in weeks if w.status != "future"]
    counts = {"done": 0, "partial": 0, "missed": 0, "pending": 0}
    for w in weeks:
        for _, r in w.slots:
            counts[r.status] = counts.get(r.status, 0) + 1
    return {
        "km": sum(w.km for w in so_far),
        "km_target": sum(w.week.km or 0 for w in so_far),
        "km_plan": sum(w.week.km or 0 for w in weeks),
        "q": counts,
        "q_total": sum(counts.values()),
        "days_to_race": (race_day - today).days,
    }


# ---------------------------------------------------------------- splits

def km_splits(pieces: list[Piece], hr: list[float | None] | None = None, on: date | None = None,
              plan: Plan | None = None) -> list[dict[str, Any]]:
    """Per-km splits from the pieces (interpolated inside a piece). The last
    split is the leftover part-km. Each split gets the nearest pace zone and,
    when hr is given (one value per piece), its time-weighted average heart rate."""
    targets = {}
    if plan and on:
        targets = {z: plan.target_pace(z, on)[0] for z in ("M", "T", "TENK", "I", "R")}
    hr = hr if hr and len(hr) == len(pieces) else [None] * len(pieces)
    out, secs, metres, hr_sum, hr_t = [], 0.0, 0.0, 0.0, 0.0

    def close(m_done: float) -> None:
        out.append({"km": len(out) + 1, "metres": m_done, "seconds": secs,
                    "hr": round(hr_sum / hr_t) if hr_t else None})

    for (s, m), h in zip(pieces, hr):
        while m > 0 and metres + m >= 1000:
            need = 1000 - metres
            frac = need / m
            secs += s * frac
            if h is not None:
                hr_sum, hr_t = hr_sum + h * s * frac, hr_t + s * frac
            close(1000.0)
            s, m = s * (1 - frac), m - need
            secs, metres, hr_sum, hr_t = 0.0, 0.0, 0.0, 0.0
        secs += s
        metres += m
        if h is not None:
            hr_sum, hr_t = hr_sum + h * s, hr_t + s
    if metres >= 50:
        close(metres)
    for sp in out:
        sp["pace"] = pace_of(sp["seconds"], sp["metres"])
        sp["zone"] = classify(sp["pace"], targets) if targets else ""
    return out


def run_sections(pieces: list[Piece], on: date, plan: Plan, zones: list[str] | None = None) -> list[Block]:
    """The run cut into sections by pace (warm-up, reps, jogs, M blocks), using
    the same rolling-average detection as grading. zones: the zones of the
    session the run counted for. Without one, steady (M) and hard (T) running
    are told apart. Using every zone at once would make reps flicker between
    I, 10k and T, which are only 13-20 s/km apart."""
    zones = zones or ["M", "T"]
    targets = {z: plan.target_pace(z, on)[0] for z in zones}
    return to_blocks([tuple(p) for p in pieces], targets)
