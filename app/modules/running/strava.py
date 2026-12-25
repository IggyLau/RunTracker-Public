"""Strava API: OAuth, token refresh, syncing runs, webhook events.

Single-athlete app ("Single Player Mode" in Strava's terms): one set of tokens,
stored in the kv table.
"""
from __future__ import annotations

import json
import secrets
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

import httpx

from ...core import config, db
from .analysis import RUN_TYPES, build_pieces, series_from_streams

SCOPE = "read,activity:read_all"
TOKENS_KEY = "strava_tokens"


class StravaNotConnected(Exception):
    pass


def new_state() -> str:
    """Random one-time value checked on the way back (stops cross-site login forgery)."""
    state = secrets.token_urlsafe(24)
    db.kv_set("oauth_state", {"value": state, "at": int(time.time())})
    return state


def check_state(state: str | None) -> bool:
    saved = db.kv_get("oauth_state") or {}
    db.kv_set("oauth_state", {})  # one use only
    fresh = time.time() - saved.get("at", 0) < 600
    return bool(state and saved.get("value") and fresh and secrets.compare_digest(state, saved["value"]))


def authorize_url(state: str) -> str:
    q = {
        "client_id": config.STRAVA_CLIENT_ID,
        "redirect_uri": config.STRAVA_REDIRECT_URI,
        "response_type": "code",
        "approval_prompt": "auto",
        "scope": SCOPE,
        "state": state,
    }
    return f"{config.STRAVA_OAUTH_BASE}/authorize?{urlencode(q)}"


def _save_tokens(payload: dict[str, Any]) -> None:
    db.kv_set(TOKENS_KEY, {
        "access_token": payload["access_token"],
        "refresh_token": payload["refresh_token"],
        "expires_at": payload["expires_at"],
        "athlete": payload.get("athlete", {}).get("id") if payload.get("athlete") else (db.kv_get(TOKENS_KEY) or {}).get("athlete"),
    })


def exchange_code(code: str) -> None:
    r = httpx.post(f"{config.STRAVA_OAUTH_BASE}/token", data={
        "client_id": config.STRAVA_CLIENT_ID,
        "client_secret": config.STRAVA_CLIENT_SECRET,
        "code": code,
        "grant_type": "authorization_code",
    }, timeout=20)
    r.raise_for_status()
    _save_tokens(r.json())


def access_token() -> str:
    tok = db.kv_get(TOKENS_KEY)
    if not tok:
        raise StravaNotConnected()
    if tok["expires_at"] - 120 < time.time():  # access tokens last ~6 hours
        r = httpx.post(f"{config.STRAVA_OAUTH_BASE}/token", data={
            "client_id": config.STRAVA_CLIENT_ID,
            "client_secret": config.STRAVA_CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": tok["refresh_token"],
        }, timeout=20)
        r.raise_for_status()
        _save_tokens(r.json())
        tok = db.kv_get(TOKENS_KEY)
    return tok["access_token"]


def is_connected() -> bool:
    return db.kv_get(TOKENS_KEY) is not None


def api_get(path: str, params: dict[str, Any] | None = None) -> Any:
    r = httpx.get(f"{config.STRAVA_API_BASE}{path}", params=params,
                  headers={"Authorization": f"Bearer {access_token()}"}, timeout=30)
    if r.status_code == 429:
        raise RuntimeError("Strava rate limit reached; try again in 15 minutes.")
    r.raise_for_status()
    return r.json()


def fetch_and_store(activity_id: int) -> bool:
    """Fetch one activity (with laps, and streams when laps are only auto-laps). Returns True if stored."""
    detail = api_get(f"/activities/{activity_id}", {"include_all_efforts": "false"})
    if detail.get("sport_type", detail.get("type")) not in RUN_TYPES:
        return False
    streams = None
    pieces, source = build_pieces(detail, None)
    if source != "laps":
        streams = api_get(f"/activities/{activity_id}/streams",
                          {"keys": "time,distance,velocity_smooth,heartrate", "key_by_type": "true"})
        pieces, source = build_pieces(detail, streams)
    hr = []
    if source == "streams" and streams and streams.get("heartrate"):
        hr = series_from_streams(streams["time"]["data"], streams["heartrate"]["data"])
    db.upsert_run({
        "id": detail["id"],
        "start_date_local": detail["start_date_local"],
        "name": detail.get("name"),
        "sport_type": detail.get("sport_type", detail.get("type")),
        "workout_type": detail.get("workout_type"),
        "distance": detail.get("distance", 0.0),
        "moving_time": detail.get("moving_time", 0),
        "elapsed_time": detail.get("elapsed_time", 0),
        "average_heartrate": detail.get("average_heartrate"),
        "pieces": json.dumps([[round(s, 1), round(m, 1)] for s, m in pieces]),
        "pieces_source": source,
        "hr": json.dumps(hr) if hr else None,
        "raw": json.dumps({"detail": detail, "streams": streams}),
        "fetched_at": int(time.time()),
    })
    return True


def sync(since_iso: str, refetch_ids: set[int] | None = None) -> dict[str, int]:
    """Pull every activity since a date that we don't have yet."""
    after = int(datetime.fromisoformat(since_iso).replace(tzinfo=timezone.utc).timestamp()) - 86400
    have = db.known_ids()
    new = 0
    page = 1
    while True:
        batch = api_get("/athlete/activities", {"after": after, "per_page": 100, "page": page})
        if not batch:
            break
        for a in batch:
            if a.get("sport_type", a.get("type")) not in RUN_TYPES:
                continue
            if a["id"] in have and not (refetch_ids and a["id"] in refetch_ids):
                continue
            if fetch_and_store(a["id"]):
                new += 1
        if len(batch) < 100:
            break
        page += 1
    purged = db.purge_raw(config.RAW_RETENTION_DAYS)
    db.kv_set("last_sync", int(time.time()))
    return {"new": new, "purged_raw": purged}


def handle_webhook_event(event: dict[str, Any]) -> None:
    """Strava push event: https://developers.strava.com/docs/webhooks/"""
    if event.get("object_type") != "activity":
        return
    aid = int(event["object_id"])
    if event.get("aspect_type") == "delete":
        db.delete_run(aid)
    else:  # create or update (e.g. you renamed it or set workout type)
        fetch_and_store(aid)
