"""Running module: calendar, week view, Strava/Garmin sync, webhook, JSON API.

Two pages:
  /running/          the calendar (Sunday-first month grid). Click a run to see
                     its per-km splits and set it as Q1, Q2 or easy. Rides, gym and
                     other activities show too, with a label, but never count as runs.
  /running/progress  am I getting fitter: weekly distance, easy pace at 150 bpm,
                     best efforts and a marathon prediction.
  /running/week      one Monday-to-Sunday plan week: progress against the plan,
                     and the Q sessions, which can be edited as blocks.
"""
from __future__ import annotations

import calendar as cal
import logging
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ...core import config, db
from ...core.auth import require_user
from . import activities, garmin, progress, strava
from .suggest import suggest as suggest_session
from .analysis import fmt_pace, km_splits, match_week, pace_of, plan_progress, run_sections, week_left
from .blocks import UNITS, ZONES, format_block, from_form
from .plan import Plan
from ..lab.metrics import run_row

router = APIRouter(prefix="/running")
log = logging.getLogger(__name__)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["pace"] = fmt_pace
templates.env.filters["hms"] = progress.fmt_time
templates.env.globals.update(week_left=week_left, format_block=format_block, ZONES=ZONES, UNITS=UNITS)
templates.env.globals.update(is_run=db.is_run, act_label=activities.label, act_summary=activities.summary)

EDITS_KEY = "slot_edits"    # {"<week n>:<slot id>": [blocks]}
ASSIGN_KEY = "run_assign"   # {"<run id>": slot id or "easy"}
SLOT_NAMES = {"RACE": "Race", "L": "Long"}


def same_origin(request: Request) -> None:
    """Refuse form posts from other websites. The browser re-sends the saved
    password on any request to this site, so login alone doesn't stop a
    malicious page from submitting a form here (CSRF).

    Modern browsers send Sec-Fetch-Site, which a page can't fake. WebKit sends
    "Origin: null" on same-site form posts because of our no-referrer policy,
    so Origin is only a fallback for browsers without Sec-Fetch-Site.
    Non-browser clients (curl, tests) send neither and are allowed: they
    need the password anyway.
    """
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        if site not in ("same-origin", "none"):
            raise HTTPException(403, "Cross-site request refused")
        return
    origin = request.headers.get("origin")
    if origin is not None and (origin == "null" or urlparse(origin).netloc != request.headers.get("host")):
        raise HTTPException(403, "Cross-site request refused")


def assignments() -> dict[int, str]:
    return {int(k): v for k, v in (db.kv_get(ASSIGN_KEY) or {}).items()}


def build_weeks(today: date | None = None):
    plan = Plan.load().apply_edits(db.kv_get(EDITS_KEY) or {})
    today = today or date.today()
    acts = db.runs_between(plan.weeks[0].start.isoformat(), plan.weeks[-1].end.isoformat())
    assign = assignments()
    return plan, today, [match_week(w, acts, plan, today, assign) for w in plan.weeks]


def run_roles(weeks) -> dict[int, dict[str, Any]]:
    """Run id -> what the plan counted it as."""
    roles: dict[int, dict[str, Any]] = {}
    for w in weeks:
        for slot, r in w.slots:
            if r.activity_id:
                roles[r.activity_id] = {"tag": SLOT_NAMES.get(slot["id"], slot["id"]), "slot": slot, "result": r,
                                        "week": w.week.n}
        for e in w.easy:
            roles[e["id"]] = {"tag": "E", "slot": None, "result": None, "week": w.week.n, "flags": e["flags"]}
    return roles


def pace_line(plan: Plan, today: date) -> str:
    """The plan's own paces, for the page footer."""
    names = [("M", "M"), ("T", "T"), ("TENK", "10k"), ("I", "I"), ("R", "R")]
    return " · ".join(f"{label} {fmt_pace(plan.target_pace(z, today)[0])}" for z, label in names if z in plan.paces)


def base_ctx(request: Request, plan: Plan, today: date) -> dict[str, Any]:
    return {
        "plan": plan, "today": today, "pace_line": pace_line(plan, today), "msg": request.query_params.get("msg"),
        "connected": strava.is_connected(), "configured": bool(config.STRAVA_CLIENT_ID),
        "garmin": garmin.is_configured(), "last_sync": db.kv_get("last_sync"),
        "data_version": db.data_version(),
        "llm_preload": bool(config.LLM_URL) and config.LLM_PRELOAD,
    }


def _zones(role: dict[str, Any] | None) -> list[str] | None:
    slot = role and role.get("slot")
    return sorted({p["zone"] for p in slot.get("parts", [])}) or None if slot else None


def _month(s: str | None, today: date) -> date:
    try:
        y, m = (int(x) for x in (s or "").split("-"))
        return date(y, m, 1)
    except ValueError:
        return today.replace(day=1)


@router.get("/progress", response_class=HTMLResponse)
def progress_page(request: Request, effort: str = "5k", user: str = Depends(require_user)):
    plan, today, weeks = build_weeks()
    runs = db.runs_with_hr(min(plan.start.isoformat(), config.RUN_HISTORY_START))
    data = progress.build(runs, plan, run_roles(weeks), today)
    names = [n for n, _ in progress.EFFORTS]
    return templates.TemplateResponse(request, "progress.html", {
        **base_ctx(request, plan, today), "p": data, "effort": effort if effort in names else "5k",
        "effort_names": names, "ref_hr": progress.ref_hr(), "ref_choices": list(progress.REF_HR_CHOICES),
        "history_start": date.fromisoformat(min(plan.start.isoformat(), config.RUN_HISTORY_START)),
        "tl": progress.training_card(runs, today),
        "sl": progress.sleep_card(db.health_between((today - timedelta(days=70)).isoformat(), today.isoformat()), today),
    })


@router.post("/settings/ref-hr", dependencies=[Depends(same_origin)])
def set_ref_hr(bpm: int = Form(...), user: str = Depends(require_user)):
    """Pick the yardstick heart rate used for "easy pace at N bpm" everywhere."""
    if bpm not in progress.REF_HR_CHOICES:
        raise HTTPException(400, "Pick 140, 145, 150 or 155.")
    db.kv_set("ref_hr", bpm)
    return RedirectResponse("/running/progress#fitness", status_code=303)


MIN_SLEEP_MIN = 180  # a night shorter than this means the watch came off: not tracked
SLEEP_BAR_FULL_MIN = 540  # a full bar is 9 h


def _hm(mins: float) -> str:
    m = int(round(mins))
    return f"{m // 60}h {m % 60:02d}"


def _sleep_info(row: dict | None) -> dict:
    """What the calendar shows for one night. `row` is the health row for the wake-up date."""
    if not row or row.get("sleep_min") is None or row["sleep_min"] < MIN_SLEEP_MIN:
        return {"ok": False, "tip": "No sleep tracked"}
    parts = [f"Sleep {_hm(row['sleep_min'])}"]
    if row.get("deep_min") is not None:
        parts.append(f"deep {int(round(row['deep_min']))} min")
    if row.get("rem_min") is not None:
        parts.append(f"REM {int(round(row['rem_min']))} min")
    if row.get("sleep_start") and row.get("sleep_end"):
        parts.append(f"{str(row['sleep_start'])[11:16]} to {str(row['sleep_end'])[11:16]}")
    if row.get("rhr"):
        parts.append(f"resting HR {int(round(row['rhr']))}")
    if row.get("hrv"):
        parts.append(f"HRV {int(round(row['hrv']))} ms")
    return {"ok": True, "text": _hm(row["sleep_min"]), "tip": " · ".join(parts),
            "pct": max(4, min(100, round(100 * row["sleep_min"] / SLEEP_BAR_FULL_MIN)))}


def _sleep_for(by_date: dict, first: str | None, day: date, today: date) -> dict | None:
    """None when there is nothing sensible to say (future day, or before the first health row)."""
    if day > today or first is None or day.isoformat() < first:
        return None
    return _sleep_info(by_date.get(day.isoformat()))


@router.get("/", response_class=HTMLResponse)
@router.get("/calendar", response_class=HTMLResponse)
def calendar_page(request: Request, month: str | None = None, run: int | None = None,
                  user: str = Depends(require_user)):
    plan, today, weeks = build_weeks()
    first = _month(month, today)
    days_in = cal.monthrange(first.year, first.month)[1]
    grid_start = first - timedelta(days=(first.weekday() + 1) % 7)  # Sunday first
    n_rows = -(-((first - grid_start).days + days_in) // 7)
    grid_end = grid_start + timedelta(days=7 * n_rows - 1)
    acts = db.activities_between(grid_start.isoformat(), grid_end.isoformat())
    by_day: dict[str, list] = {}
    for a in acts:
        by_day.setdefault(a["start_date_local"][:10], []).append(a)
    roles = run_roles(weeks)
    rows = [[grid_start + timedelta(days=7 * r + c) for c in range(7)] for r in range(n_rows)]
    month_runs = [a for a in acts if db.is_run(a) and a["start_date_local"][:7] == first.strftime("%Y-%m")]
    health = db.health_between("2000-01-01", grid_end.isoformat())
    health_by_date = {h["date"]: h for h in health}
    first_health = health[0]["date"] if health else None
    sleep = {d.isoformat(): _sleep_for(health_by_date, first_health, d, today)
             for row in rows for d in row}

    detail = None
    if run is not None:
        a = db.get_activity(run)
        if a and not db.is_run(a):
            d = date.fromisoformat(a["start_date_local"][:10])
            detail = {"is_run": False, "run": a, "date": d, "label": activities.label(a),
                      "duration": activities.duration(a), "sleep": _sleep_for(health_by_date, first_health, d, today)}
        elif a:
            d = date.fromisoformat(a["start_date_local"][:10])
            wk = plan.week_for(d)
            detail = {
                "is_run": True,
                "run": a, "date": d, "role": roles.get(a["id"]), "week": wk,
                "pace": pace_of(a["moving_time"], a["distance"]),
                "splits": km_splits([tuple(p) for p in a["pieces"]], hr=a.get("hr"), on=d, plan=plan),
                "sections": run_sections(a["pieces"], d, plan, _zones(roles.get(a["id"])))
                            if len(a["pieces"]) > 1 else [],
                "assigned": assignments().get(a["id"]),
                "has_hr": bool(a.get("hr")),
                "sleep": _sleep_for(health_by_date, first_health, d, today),
                "stats": run_row(a, "E", ""),
                "matched": progress.matched(
                    a["id"], db.runs_with_hr(min(plan.start.isoformat(), config.RUN_HISTORY_START)), roles),
            }
    prev_m = (first - timedelta(days=1)).replace(day=1)
    next_m = (first + timedelta(days=32)).replace(day=1)
    return templates.TemplateResponse(request, "calendar.html", base_ctx(request, plan, today) | {
        "first": first, "rows": rows, "by_day": by_day, "sleep": sleep, "roles": roles, "detail": detail, "ref_hr": progress.ref_hr(),
        "prev_m": prev_m, "next_m": next_m, "month_km": sum(a["distance"] for a in month_runs) / 1000,
        "month_count": len(month_runs),
    })


@router.post("/runs/{run_id}/assign", dependencies=[Depends(same_origin)])
def assign_run(run_id: int, slot: str = Form(...), user: str = Depends(require_user)):
    a = db.get_run(run_id)
    if not a:
        raise HTTPException(404)
    d = date.fromisoformat(a["start_date_local"][:10])
    plan = Plan.load()
    wk = plan.week_for(d)
    valid = {"auto", "easy"} | ({s["id"] for s in wk.slots} if wk else set())
    if slot not in valid:
        raise HTTPException(400, "That session isn't in this run's week")
    current = db.kv_get(ASSIGN_KEY) or {}
    if slot == "auto":
        current.pop(str(run_id), None)
    else:
        # a slot holds one run: free it from any other run in the same week
        for rid, sid in list(current.items()):
            other = db.get_run(int(rid))
            if sid == slot and other and wk and wk.contains(date.fromisoformat(other["start_date_local"][:10])):
                current.pop(rid)
        current[str(run_id)] = slot
    db.kv_set(ASSIGN_KEY, current)
    return RedirectResponse(f"/running/calendar?month={d:%Y-%m}&run={run_id}", status_code=303)


@router.get("/week", response_class=HTMLResponse)
def week_page(request: Request, n: int | None = None, edit: str | None = None, err: str | None = None,
              suggest: str | None = None, user: str = Depends(require_user)):
    plan, today, weeks = build_weeks()
    if n is None:
        cur = plan.week_for(today)
        n = cur.n if cur else (weeks[0].week.n if today < plan.weeks[0].start else weeks[-1].week.n)
    w = next((x for x in weeks if x.week.n == n), None)
    if w is None:
        raise HTTPException(404)
    acts = db.runs_between(w.week.start.isoformat(), w.week.end.isoformat())
    by_day: dict[str, list] = {}
    for a in acts:
        by_day.setdefault(a["start_date_local"][:10], []).append(a)
    ns = [x.week.n for x in weeks]
    i = ns.index(n)
    ideas = None
    slot = w.week.slot(suggest) if suggest else None
    if slot is not None:
        ideas = suggest_session(slot, w.week.km, w.week.start, plan)
    return templates.TemplateResponse(request, "week.html", base_ctx(request, plan, today) | {
        "w": w, "by_day": by_day, "roles": run_roles(weeks), "edit": edit, "err": err,
        "suggest": suggest if ideas else None, "ideas": ideas,
        "prev_n": ns[i - 1] if i > 0 else None, "next_n": ns[i + 1] if i + 1 < len(ns) else None,
        "progress": plan_progress(weeks, plan.race_date, today), "race_week": plan.is_race_week(w.week),
    })


@router.post("/week/{n}/slots/{slot_id}", dependencies=[Depends(same_origin)])
def edit_slot(n: int, slot_id: str, action: str = Form("save"),
              reps: list[str] = Form([]), amount: list[str] = Form([]), unit: list[str] = Form([]),
              zone: list[str] = Form([]), rest: list[str] = Form([]), user: str = Depends(require_user)):
    plan = Plan.load()
    wk = next((w for w in plan.weeks if w.n == n), None)
    slot = wk.slot(slot_id) if wk else None
    if slot is None or slot["type"] == "race":
        raise HTTPException(404)
    edits = db.kv_get(EDITS_KEY) or {}
    key = f"{n}:{slot_id}"
    if action == "reset":
        edits.pop(key, None)
    else:
        try:
            edits[key] = from_form(reps, amount, unit, zone, rest)
        except ValueError as e:
            return RedirectResponse(f"/running/week?n={n}&edit={quote(slot_id)}&err={quote(str(e))}", status_code=303)
    db.kv_set(EDITS_KEY, edits)
    return RedirectResponse(f"/running/week?n={n}", status_code=303)


@router.get("/connect")
def connect(user: str = Depends(require_user)):
    if not config.STRAVA_CLIENT_ID:
        raise HTTPException(500, "Set STRAVA_CLIENT_ID and STRAVA_CLIENT_SECRET first (see README).")
    return RedirectResponse(strava.authorize_url(strava.new_state()))


@router.get("/callback")
def callback(code: str | None = None, scope: str = "", state: str | None = None, error: str | None = None,
             user: str = Depends(require_user)):
    if not strava.check_state(state):
        raise HTTPException(400, "Login link expired or not started from this app. Click Connect Strava again.")
    if error or not code:
        return RedirectResponse(f"/running/?msg=Strava+connection+cancelled")
    if "activity:read" not in scope:
        return RedirectResponse("/running/?msg=Please+allow+access+to+your+activities")
    strava.exchange_code(code)
    plan = Plan.load()
    res = strava.sync(plan.start.isoformat())
    return RedirectResponse(f"/running/?msg=Connected.+Imported+{res['new']}+runs")


@router.post("/sync", dependencies=[Depends(same_origin)])
def sync(user: str = Depends(require_user)):
    plan = Plan.load()
    try:
        res = strava.sync(plan.start.isoformat())
    except strava.StravaNotConnected:
        return RedirectResponse("/running/?msg=Connect+Strava+first", status_code=303)
    except RuntimeError as e:
        return RedirectResponse("/running/?msg=Strava+rate+limit+reached;+try+again+in+15+minutes", status_code=303)
    return RedirectResponse(f"/running/?msg=Synced:+{res['new']}+new+runs", status_code=303)


@router.post("/garmin/sync", dependencies=[Depends(same_origin)])
def garmin_sync(user: str = Depends(require_user)):
    plan = Plan.load()
    try:
        res = garmin.sync(min(plan.start.isoformat(), config.RUN_HISTORY_START))
    except garmin.GarminNotConfigured:
        return RedirectResponse("/running/?msg=Add+GARMIN_API_KEY+to+.env+first", status_code=303)
    except RuntimeError:
        return RedirectResponse("/running/?msg=Garmin+rate+limit+reached;+try+again+later", status_code=303)
    except Exception as e:  # httpx errors carry the URL, never the auth header
        log.error("Garmin sync failed: %s", e)
        return RedirectResponse("/running/?msg=Garmin+sync+failed;+check+the+server+log", status_code=303)
    return RedirectResponse(f"/running/?msg=Garmin:+{res['new']}+new+activities", status_code=303)


# Strava webhooks: no login (Strava calls these), protected by the verify token
@router.get("/webhook")
def webhook_verify(request: Request):
    if not config.STRAVA_WEBHOOK_ENABLED:
        raise HTTPException(404)
    q = request.query_params
    if q.get("hub.verify_token") != config.WEBHOOK_VERIFY_TOKEN:
        raise HTTPException(403)
    return JSONResponse({"hub.challenge": q.get("hub.challenge")})


@router.post("/webhook")
async def webhook_event(request: Request, background: BackgroundTasks):
    if not config.STRAVA_WEBHOOK_ENABLED:
        raise HTTPException(404)
    try:
        event = await request.json()
    except ValueError:
        raise HTTPException(400) from None
    if not isinstance(event, dict):
        raise HTTPException(400)
    tok = db.kv_get(strava.TOKENS_KEY) or {}
    if tok.get("athlete") and event.get("owner_id") != tok["athlete"]:
        raise HTTPException(403)
    background.add_task(strava.handle_webhook_event, event)  # Strava wants a reply within 2 s
    return {"ok": True}


@router.get("/api/weeks")
def api_weeks(user: str = Depends(require_user)):
    """JSON for other clients (phone app, widgets) — same data as the dashboard."""
    plan, today, weeks = build_weeks()
    out = []
    for w in weeks:
        out.append({
            "n": w.week.n, "start": w.week.start.isoformat(), "end": w.week.end.isoformat(),
            "target_km": w.week.km, "km": round(w.km, 1), "status": w.status,
            "slots": [{"slot": s, "result": asdict(r)} for s, r in w.slots],
            "easy": w.easy,
        })
    return {"plan": plan.name, "today": today.isoformat(), "weeks": out}
