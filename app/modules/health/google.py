"""Google Health API: Fitbit sleep, resting heart rate, HRV and other overnight vitals.

Read-only health scopes only. No activity or exercise data (runs come from
Garmin). Tokens live in the kv table like Strava's. Health data stays on
this machine and is never sent to AI tools.

Docs: https://developers.google.com/health (setup, scopes, data types,
filters). Field names below follow the v4 REST reference.
"""
from __future__ import annotations

import secrets
import time
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ...core import config, db

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://health.googleapis.com/v4/users/me"
SCOPES = [
    "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
    "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly",
]
TOKENS_KEY = "google_tokens"
STATE_KEY = "google_oauth_state"

# data type (URL, kebab-case) -> (JSON field, value field, our column)
DAILY = {
    "daily-resting-heart-rate": ("dailyRestingHeartRate", "beatsPerMinute", "rhr"),
    "daily-heart-rate-variability": ("dailyHeartRateVariability", "averageHeartRateVariabilityMilliseconds", "hrv"),
    "daily-oxygen-saturation": ("dailyOxygenSaturation", "averagePercentage", "spo2"),
    "daily-respiratory-rate": ("dailyRespiratoryRate", None, "resp"),  # value field not documented yet
    "daily-sleep-temperature-derivations": ("dailySleepTemperatureDerivations", None, "skin_temp"),
}


class GoogleNotConnected(Exception):
    pass


def is_configured() -> bool:
    return bool(config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET)


def is_connected() -> bool:
    return bool((db.kv_get(TOKENS_KEY) or {}).get("refresh_token"))


# ---------------------------------------------------------------- OAuth

def authorize_url() -> str:
    state = secrets.token_urlsafe(24)
    db.kv_set(STATE_KEY, {"value": state, "at": int(time.time())})
    q = {
        "client_id": config.GOOGLE_CLIENT_ID, "redirect_uri": config.GOOGLE_REDIRECT_URI,
        "response_type": "code", "scope": " ".join(SCOPES), "state": state,
        "access_type": "offline", "prompt": "consent", "include_granted_scopes": "false",
    }
    return f"{AUTH_URL}?{urlencode(q)}"


def check_state(state: str | None) -> bool:
    saved = db.kv_get(STATE_KEY) or {}
    db.kv_set(STATE_KEY, {})  # one use only
    fresh = time.time() - saved.get("at", 0) < 900
    return bool(state and saved.get("value") and fresh and secrets.compare_digest(state, saved["value"]))


def code_from_pasted(url: str) -> tuple[str | None, str | None]:
    """The address Google sent you to (https://www.google.com/?state=...&code=...) -> (code, state)."""
    q = parse_qs(urlparse(url.strip()).query)
    return (q.get("code") or [None])[0], (q.get("state") or [None])[0]


def _save(payload: dict[str, Any]) -> None:
    old = db.kv_get(TOKENS_KEY) or {}
    db.kv_set(TOKENS_KEY, {
        "access_token": payload["access_token"],
        "refresh_token": payload.get("refresh_token") or old.get("refresh_token"),
        "expires_at": int(time.time()) + int(payload.get("expires_in", 3600)),
        "refresh_expires_at": (int(time.time()) + int(payload["refresh_token_expires_in"]))
        if payload.get("refresh_token_expires_in") else old.get("refresh_expires_at"),
    })


def exchange_code(code: str) -> None:
    r = httpx.post(TOKEN_URL, data={
        "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
        "code": code, "grant_type": "authorization_code", "redirect_uri": config.GOOGLE_REDIRECT_URI,
    }, timeout=20)
    r.raise_for_status()
    _save(r.json())


def access_token() -> str:
    tok = db.kv_get(TOKENS_KEY) or {}
    if not tok.get("refresh_token"):
        raise GoogleNotConnected()
    if tok.get("expires_at", 0) - 120 < time.time():
        r = httpx.post(TOKEN_URL, data={
            "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
            "refresh_token": tok["refresh_token"], "grant_type": "refresh_token",
        }, timeout=20)
        if r.status_code in (400, 401):  # refresh token expired (7 days in Testing mode) or revoked
            db.kv_set(TOKENS_KEY, {})
            raise GoogleNotConnected()
        r.raise_for_status()
        _save(r.json())
        tok = db.kv_get(TOKENS_KEY)
    return tok["access_token"]


def disconnect() -> None:
    db.kv_set(TOKENS_KEY, {})


def _get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    r = httpx.get(f"{API}{path}", params=params, headers={"Authorization": f"Bearer {access_token()}"}, timeout=30)
    r.raise_for_status()
    return r.json()


def _pages(path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    out, token = [], None
    for _ in range(200):
        data = _get(path, {**params, **({"pageToken": token} if token else {})})
        out += data.get("dataPoints", [])
        token = data.get("nextPageToken")
        if not token:
            break
    return out


# ---------------------------------------------------------------- reading values

def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _civil(d: Any) -> str | None:
    """{"year":2026,"month":3,"day":4} or "2026-03-04" -> "2026-03-04"."""
    if isinstance(d, dict) and d.get("year"):
        return f"{int(d['year']):04d}-{int(d.get('month', 1)):02d}-{int(d.get('day', 1)):02d}"
    if isinstance(d, str) and len(d) >= 10:
        return d[:10]
    return None


def _first_number(obj: dict[str, Any], skip: set[str]) -> float | None:
    """Fallback when a value field isn't documented: the first numeric leaf that isn't a date part."""
    for k, v in obj.items():
        if k in skip or k in ("date", "year", "month", "day"):
            continue
        if isinstance(v, dict):
            n = _first_number(v, skip)
            if n is not None:
                return n
        n = _num(v)
        if n is not None:
            return n
    return None


def parse_daily(data_type: str, points: list[dict[str, Any]]) -> dict[str, float]:
    field, value_key, _ = DAILY[data_type]
    out = {}
    for p in points:
        body = p.get(field) or {}
        day = _civil(body.get("date"))
        if not day:
            continue
        if data_type == "daily-sleep-temperature-derivations":
            night, base = _num(body.get("nightlyTemperatureCelsius")), _num(body.get("baselineTemperatureCelsius"))
            val = (night - base) if night is not None and base is not None else None
        else:
            val = _num(body.get(value_key)) if value_key else _first_number(body, set())
        if val is not None:
            out[day] = val
    return out


def parse_sleep(points: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Main sleep per morning: the longest session ending on that date."""
    out: dict[str, dict[str, Any]] = {}
    for p in points:
        s = p.get("sleep") or {}
        iv, summ = s.get("interval") or {}, s.get("summary") or {}
        end = iv.get("civilEndTime") or iv.get("endTime")
        day = _civil(end)
        asleep = _num(summ.get("minutesAsleep"))
        if not day or asleep is None:
            continue
        stages = {(x.get("type") or "").upper(): _num(x.get("minutes")) for x in summ.get("stagesSummary") or []}
        row = {"sleep_min": asleep, "awake_min": _num(summ.get("minutesAwake")),
               "deep_min": stages.get("DEEP"), "rem_min": stages.get("REM"), "light_min": stages.get("LIGHT"),
               "sleep_start": (iv.get("civilStartTime") or iv.get("startTime") or "")[:19] or None,
               "sleep_end": (end or "")[:19] or None}
        if day not in out or asleep > (out[day]["sleep_min"] or 0):
            out[day] = row
    return out


# ---------------------------------------------------------------- sync

def sync(since_iso: str, until: date | None = None) -> dict[str, int]:
    """Pull sleep and daily vitals from since_iso to today into health_daily."""
    until = until or date.today() + timedelta(days=1)
    counts: dict[str, int] = {}
    start = date.fromisoformat(since_iso)
    # Sleep: filter on end time only; page size is capped at 25.
    pts = _pages("/dataTypes/sleep/dataPoints:reconcile", {
        "filter": f'sleep.interval.civil_end_time >= "{start.isoformat()}T00:00:00" AND '
                  f'sleep.interval.civil_end_time < "{until.isoformat()}T00:00:00"',
        "pageSize": 25})
    nights = parse_sleep(pts)
    for day, row in nights.items():
        db.upsert_health(day, row)
    counts["sleep"] = len(nights)
    for dtype, (_, _, col) in DAILY.items():
        snake = dtype.replace("-", "_")
        try:
            pts = _pages(f"/dataTypes/{dtype}/dataPoints:reconcile", {
                "filter": f'{snake}.date >= "{start.isoformat()}" AND {snake}.date < "{until.isoformat()}"',
                "pageSize": 1000})
        except httpx.HTTPStatusError as e:  # a type the device doesn't record: skip it, keep the rest
            counts[col] = -e.response.status_code
            continue
        vals = parse_daily(dtype, pts)
        for day, v in vals.items():
            db.upsert_health(day, {col: v})
        counts[col] = len(vals)
    db.kv_set("google_last_sync", int(time.time()))
    return counts


def shape(obj: Any, depth: int = 0) -> Any:
    """Key structure of a response with every value removed, for debugging new data types."""
    if depth > 6:
        return "…"
    if isinstance(obj, dict):
        return {k: shape(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        return [shape(obj[0], depth + 1)] if obj else []
    return type(obj).__name__
