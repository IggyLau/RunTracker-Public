"""Automatic sync on page open."""
import time
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core import config, db
from app.modules.autosync import routes as autosync
from app.modules.health import google
from app.modules.running import garmin

AUTH = ("u", "pw")


@pytest.fixture()
def calls(tmp_path, monkeypatch, auth_password_hash):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", auth_password_hash)
    monkeypatch.setattr(config, "GARMIN_API_KEY", "k")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "s")
    monkeypatch.setattr(autosync, "_last", {})
    seen = []
    monkeypatch.setattr(garmin, "sync", lambda since: seen.append("garmin"))
    monkeypatch.setattr(google, "sync", lambda since: seen.append("google"))
    return seen


@pytest.fixture()
def client(calls):
    from app.main import app
    return TestClient(app)


def post(client):
    r = client.post("/autosync", auth=AUTH)
    assert r.status_code == 200
    return r.json()


def test_syncs_both_then_waits_out_the_cooldown(client, calls):
    d = post(client)
    assert (d["garmin"], d["google"]) == ("ok", "ok") and calls == ["garmin", "google"]
    post(client)
    assert len(calls) == 2
    autosync._last.update({k: (t - 61, s) for k, (t, s) in autosync._last.items()})
    post(client)
    assert len(calls) == 4


def test_one_source_failing_does_not_stop_the_other(client, calls, monkeypatch):
    def boom(since):
        raise RuntimeError("rate limit")
    monkeypatch.setattr(garmin, "sync", boom)
    d = post(client)
    assert (d["garmin"], d["google"]) == ("failed", "ok") and calls == ["google"]


def test_expired_google_login_is_reported_and_retried_at_once(client, calls, monkeypatch):
    ok = google.sync

    def expired(since):
        raise google.GoogleNotConnected()
    monkeypatch.setattr(google, "sync", expired)
    assert post(client)["google"] == "reconnect"
    monkeypatch.setattr(google, "sync", ok)
    assert post(client)["google"] == "ok"


def test_unconfigured_sources_are_off(client, calls, monkeypatch):
    monkeypatch.setattr(config, "GARMIN_API_KEY", None)
    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", None)
    d = post(client)
    assert (d["garmin"], d["google"]) == ("off", "off") and calls == []


def test_version_moves_only_when_data_changes(client):
    db.upsert_health("2026-12-01", {"sleep_min": 400})
    v = post(client)["version"]
    assert f'"{v}"' in client.get("/health/", auth=AUTH).text  # the page was drawn from this version
    db.upsert_health("2026-12-01", {"sleep_min": 400})
    assert post(client)["version"] == v
    db.upsert_health("2026-12-02", {"sleep_min": 410})
    assert post(client)["version"] != v


def test_health_window(calls):
    assert autosync.health_since() == config.RUN_HISTORY_START
    db.kv_set("google_last_sync", int(time.time()))
    assert autosync.health_since() == max(config.RUN_HISTORY_START, (date.today() - timedelta(days=7)).isoformat())
