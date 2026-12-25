"""Settings, read from environment variables (or a .env file in the project root)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")


def _get(name: str, default: str | None = None) -> str | None:
    v = os.getenv(name)
    return v if v not in (None, "") else default


STRAVA_CLIENT_ID = _get("STRAVA_CLIENT_ID")
STRAVA_CLIENT_SECRET = _get("STRAVA_CLIENT_SECRET")
# Where Strava sends you back after you approve the app. Its domain must match
# the "Authorization Callback Domain" in your Strava API settings.
STRAVA_REDIRECT_URI = _get("STRAVA_REDIRECT_URI", "http://localhost:8000/running/callback")
# Strava announced a new host (https://api-v3.strava.com) from Jan 4, 2027.
# Switch this once you have tested against it.
STRAVA_API_BASE = _get("STRAVA_API_BASE", "https://www.strava.com/api/v3")
STRAVA_OAUTH_BASE = _get("STRAVA_OAUTH_BASE", "https://www.strava.com/oauth")
WEBHOOK_VERIFY_TOKEN = _get("WEBHOOK_VERIFY_TOKEN", "change-me")
# Strava can only reach the webhook on a public URL. On a private network it can't,
# so it stays off: otherwise anyone who can reach the app could forge events.
STRAVA_WEBHOOK_ENABLED = (_get("STRAVA_WEBHOOK_ENABLED") or "").lower() in ("1", "true", "yes")

# Garmin Connect Personal API key (https://connect.garmin.com/app/settings/personalApiToken).
# Read-only. Exchanged for a 24 h bearer token on each sync.
GARMIN_API_KEY = _get("GARMIN_API_KEY")

# Google Health API (Fitbit sleep, resting HR, HRV). Read-only health scopes, no activity data.
GOOGLE_CLIENT_ID = _get("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = _get("GOOGLE_CLIENT_SECRET")
# https://www.google.com = paste the address back by hand. With HTTPS, use
# https://YOUR-DOMAIN/health/google/callback for a normal redirect.
GOOGLE_REDIRECT_URI = _get("GOOGLE_REDIRECT_URI", "https://www.google.com")
# Garmin sync also pulls runs from this date onto the calendar (history before the plan).
RUN_HISTORY_START = _get("RUN_HISTORY_START", "2026-01-01")

# Dashboard password verifier, required for network access. Detect the old
# setting so an unmigrated installation never falls back to local-only mode.
APP_PASSWORD_HASH = _get("APP_PASSWORD_HASH")
LEGACY_PASSWORD_CONFIGURED = bool(_get("APP_PASSWORD"))

# Local language model for the Lab's Ask box: Ollama on this machine. Off when unset.
# From inside Docker on a Mac: http://host.docker.internal:11434 (Ollama listens on 127.0.0.1 only).
LLM_URL = _get("LLM_URL")
LLM_MODEL = _get("LLM_MODEL", "qwen3.5:9b")
# Load the model (and have it read its instructions) whenever a page opens, so a
# question doesn't wait for that. Uses ~8 GB of RAM while loaded.
LLM_PRELOAD = (_get("LLM_PRELOAD") or "").lower() in ("1", "true", "yes")
# How long Ollama keeps the model in memory after the last use.
LLM_KEEP_ALIVE = _get("LLM_KEEP_ALIVE", "15m")

DB_PATH = Path(_get("DB_PATH", str(ROOT / "data" / "tracker.db")))
# The training plan. Point this at your own copy so updates never touch it.
PLAN_PATH = Path(_get("PLAN_PATH", str(ROOT / "data" / "plan.json")))
# Days to keep the raw Strava JSON and streams before deleting them. The
# derived pieces and summaries are kept. Check Strava's API Agreement for the
# storage rules that apply to you before raising this.
RAW_RETENTION_DAYS = int(_get("RAW_RETENTION_DAYS", "7"))
