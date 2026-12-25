"""Health module: connect Google (Fitbit) and sync sleep, resting HR and HRV.

  /health/                    connection status, sync, recent nights
  /health/google/connect      start Google sign-in
  /health/google/paste        (POST) the https://www.google.com/?code=... address, while
                              GOOGLE_REDIRECT_URI is google.com
  /health/google/callback     normal redirect, once GOOGLE_REDIRECT_URI is your HTTPS address
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, FileSystemLoader

from ...core import config, db
from ...core.auth import require_user
from ..running.plan import Plan
from ..running.routes import base_ctx, same_origin
from . import google

router = APIRouter(prefix="/health")
log = logging.getLogger(__name__)
here = Path(__file__).parent
templates = Jinja2Templates(directory=str(here / "templates"))
templates.env.loader = ChoiceLoader([FileSystemLoader(str(here / "templates")),
                                     FileSystemLoader(str(here.parent / "running" / "templates"))])


def _back(msg: str) -> RedirectResponse:
    return RedirectResponse(f"/health/?msg={quote(msg)}", status_code=303)


@router.get("/", response_class=HTMLResponse)
def health_page(request: Request, user: str = Depends(require_user)):
    today = date.today()
    rows = db.health_between((today - timedelta(days=21)).isoformat(), today.isoformat())
    tok = db.kv_get(google.TOKENS_KEY) or {}
    return templates.TemplateResponse(request, "health.html", base_ctx(request, Plan.load(), today) | {
        "page": "health", "g_configured": google.is_configured(), "g_connected": google.is_connected(),
        "paste_mode": "google.com" in (config.GOOGLE_REDIRECT_URI or ""),
        "refresh_expires_at": tok.get("refresh_expires_at"), "g_last_sync": db.kv_get("google_last_sync"),
        "rows": list(reversed(rows)),
    })


@router.get("/google/connect")
def google_connect(user: str = Depends(require_user)):
    if not google.is_configured():
        raise HTTPException(500, "Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env first (see README).")
    return RedirectResponse(google.authorize_url())


def _finish(code: str | None, state: str | None) -> RedirectResponse:
    if not google.check_state(state):
        return _back("Sign-in link expired or didn't match. Press Connect again.")
    if not code:
        return _back("No code in that address. Copy the whole address after approving.")
    try:
        google.exchange_code(code)
    except httpx.HTTPError as e:
        log.warning("google token exchange failed: %s", type(e).__name__)
        return _back("Google refused the code. Press Connect again (codes work once, for a few minutes).")
    return _back("Connected to Google. Press Sync health.")


@router.post("/google/paste", dependencies=[Depends(same_origin)])
def google_paste(url: str = Form(..., max_length=4000), user: str = Depends(require_user)):
    code, state = google.code_from_pasted(url)
    return _finish(code, state)


@router.get("/google/callback")
def google_callback(code: str | None = None, state: str | None = None, error: str | None = None,
                    user: str = Depends(require_user)):
    if error:
        return _back("Google sign-in was cancelled.")
    return _finish(code, state)


def _reason(r: httpx.Response) -> str:
    """Google's own explanation (an error message, never health data), shortened."""
    try:
        err = r.json().get("error", {})
    except ValueError:
        return "no details."
    reasons = {d.get("reason") for d in err.get("details", []) if isinstance(d, dict)}
    if "SERVICE_DISABLED" in reasons:
        return "the Google Health API is turned off in your Google Cloud project. Enable it, wait a few minutes, then sync again."
    return (err.get("message") or "no details.")[:200]


@router.post("/google/sync", dependencies=[Depends(same_origin)])
def google_sync(user: str = Depends(require_user)):
    try:
        counts = google.sync(config.RUN_HISTORY_START)
    except google.GoogleNotConnected:
        return _back("Google isn't connected (or the 7-day test login expired). Press Connect.")
    except httpx.HTTPStatusError as e:
        return _back(f"Google returned {e.response.status_code}: {_reason(e.response)}")
    parts = [f"{n} nights of sleep" if k == "sleep" else f"{k.upper()} {n} days" for k, n in counts.items() if n >= 0]
    missing = [k.upper() for k, n in counts.items() if n < 0]
    return _back("Synced: " + ", ".join(parts) + (f". Not available: {', '.join(missing)}" if missing else ""))


@router.post("/google/disconnect", dependencies=[Depends(same_origin)])
def google_disconnect(user: str = Depends(require_user)):
    google.disconnect()
    return _back("Disconnected from Google. Stored health data is kept.")


@router.get("/google/shape")
def google_shape(data_type: str, user: str = Depends(require_user)):
    """Key structure (no values) of one data type's response, for fixing field names."""
    if data_type not in {"sleep", *google.DAILY}:
        raise HTTPException(404)
    start = (date.today() - timedelta(days=7)).isoformat()
    snake = data_type.replace("-", "_")
    flt = (f'sleep.interval.civil_end_time >= "{start}T00:00:00"' if data_type == "sleep"
           else f'{snake}.date >= "{start}"')
    try:
        data = google._get(f"/dataTypes/{data_type}/dataPoints:reconcile", {"filter": flt, "pageSize": 5})
    except google.GoogleNotConnected:
        raise HTTPException(409, "Not connected")
    except httpx.HTTPStatusError as e:
        return JSONResponse({"status": e.response.status_code}, status_code=200)
    return JSONResponse(google.shape(data))
