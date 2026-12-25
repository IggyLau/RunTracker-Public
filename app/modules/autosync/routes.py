"""Automatic sync: every page calls POST /autosync when it opens.

Pulls new Garmin runs and Google health data, then says which version of the
data is stored now. The page knows which version it was drawn from, so it
refreshes itself only when something really changed.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, timedelta
from typing import Callable

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ...core import config, db
from ...core.auth import require_user
from ..health import google
from ..running import garmin
from ..running.plan import Plan
from ..running.routes import same_origin

router = APIRouter()
log = logging.getLogger(__name__)

# Clicking from page to page shouldn't call Garmin and Google every time.
COOLDOWN_S = 60
# Health values for recent nights can still change, so re-read a week before the last sync.
HEALTH_OVERLAP_DAYS = 7

_lock = threading.Lock()  # one sync at a time; a second page waits for the first
_last: dict[str, tuple[float, str]] = {}  # source -> (when it finished, its status)


def health_since() -> str:
    last = db.kv_get("google_last_sync")
    if not last:
        return config.RUN_HISTORY_START
    return max(config.RUN_HISTORY_START, (date.fromtimestamp(last) - timedelta(days=HEALTH_OVERLAP_DAYS)).isoformat())


def _garmin() -> str:
    if not garmin.is_configured():
        return "off"
    garmin.sync(min(Plan.load().start.isoformat(), config.RUN_HISTORY_START))
    return "ok"


def _google() -> str:
    if not google.is_configured():
        return "off"
    try:
        google.sync(health_since())
    except google.GoogleNotConnected:
        return "reconnect"
    return "ok"


def _run(name: str, fn: Callable[[], str]) -> str:
    done, status = _last.get(name, (0.0, ""))
    # "reconnect" and "off" call nobody, so they are always checked again.
    if status in ("ok", "failed") and time.monotonic() - done < COOLDOWN_S:
        return status
    try:
        status = fn()
    except Exception as e:  # one source failing must not stop the other
        log.warning("auto sync: %s failed: %s", name, type(e).__name__)
        status = "failed"
    _last[name] = (time.monotonic(), status)
    return status


@router.post("/autosync", dependencies=[Depends(same_origin)])
def autosync(user: str = Depends(require_user)):
    with _lock:
        out = {"garmin": _run("garmin", _garmin), "google": _run("google", _google)}
    return JSONResponse(out | {"version": db.data_version()})
