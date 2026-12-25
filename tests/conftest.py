"""Keep the tests away from your own settings, plan and data.

These are set before the app loads. A value that is already set, even an empty one,
wins over .env, so running the tests never uses your keys or your database.
"""
import os
import tempfile
from pathlib import Path

for name in ("STRAVA_CLIENT_ID", "STRAVA_CLIENT_SECRET", "GARMIN_API_KEY", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
             "GOOGLE_REDIRECT_URI", "APP_PASSWORD", "APP_PASSWORD_HASH", "STRAVA_WEBHOOK_ENABLED", "WEBHOOK_VERIFY_TOKEN",
             "RUN_HISTORY_START", "RAW_RETENTION_DAYS", "LLM_URL", "LLM_MODEL", "LLM_PRELOAD", "LLM_KEEP_ALIVE"):
    os.environ[name] = ""
os.environ["DB_PATH"] = str(Path(tempfile.mkdtemp(prefix="runtracker-tests-")) / "tests.db")
os.environ["PLAN_PATH"] = str(Path(__file__).parent / "fixtures" / "plan.json")

import pytest  # noqa: E402
from argon2 import PasswordHasher  # noqa: E402


@pytest.fixture(scope="session")
def auth_password_hash():
    return PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1).hash("pw")
