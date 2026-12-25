"""App-wide contract: the things that must keep working whatever changes.

Routes are discovered from the app itself, so a new route is covered automatically,
and one that is neither protected nor on the public list fails here until it is
thought about.
"""
import re
import time
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.core import config, db
from app.modules.running import routes, strava
from test_app import fake_api_get

# The only routes that answer without a password, and why.
PUBLIC = {
    ("GET", "/"): "redirects to the dashboard (which needs login)",
    ("GET", "/healthz"): "liveness check for Docker; returns {ok: true}, no data",
    ("GET", "/running/webhook"): "Strava calls it; off unless enabled, checked by verify token",
    ("POST", "/running/webhook"): "Strava calls it; off unless enabled, checked by athlete id",
}
PAGES = ["/running/", "/running/calendar", "/running/calendar?month=2026-03&run=101", "/running/week",
         "/running/week?n=15", "/running/progress", "/running/progress?effort=10k", "/health/", "/lab/"]
JSON = ["/running/api/weeks", "/lab/data.json"]
HEADERS = ["content-security-policy", "x-frame-options", "x-content-type-options", "referrer-policy"]


def all_routes():
    from app.main import app
    for r in app.routes:
        for x in (r.original_router.routes if hasattr(r, "original_router") else [r]):
            for m in sorted(getattr(x, "methods", None) or []):
                if m != "HEAD":
                    yield m, x.path


@pytest.fixture()
def client(tmp_path, monkeypatch, auth_password_hash):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "c.db")
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", auth_password_hash)
    monkeypatch.setattr(config, "STRAVA_CLIENT_ID", "1")
    monkeypatch.setattr(strava, "api_get", fake_api_get)
    orig = routes.build_weeks
    monkeypatch.setattr(routes, "build_weeks", lambda today=None: orig(date(2026, 3, 29)))
    from app.main import app
    return TestClient(app)


@pytest.fixture()
def synced(client):
    db.kv_set(strava.TOKENS_KEY, {"access_token": "x", "refresh_token": "y", "expires_at": time.time() + 3600, "athlete": 7})
    assert client.post("/running/sync", auth=("me", "pw"), follow_redirects=False).status_code == 303
    for i, d in enumerate(["2026-03-20", "2026-03-21", "2026-03-22", "2026-03-23", "2026-03-24", "2026-03-25"]):
        db.upsert_health(d, {"sleep_min": 400 + 10 * i, "rhr": 52, "hrv": 60 - i})
    return client


@pytest.mark.parametrize("method,path", sorted(set(all_routes())))
def test_every_route_needs_login_or_is_on_the_public_list(client, method, path):
    url = re.sub(r"\{[^}]+\}", "1", path)
    r = client.request(method, url, follow_redirects=False)
    if (method, path) in PUBLIC:
        assert r.status_code != 500
    else:
        assert r.status_code == 401, f"{method} {path} answered {r.status_code} without a password"


@pytest.mark.parametrize("path", PAGES + JSON)
def test_every_page_renders_with_data(synced, path):
    r = synced.get(path, auth=("me", "pw"))
    assert r.status_code == 200, path
    assert "Traceback" not in r.text and "Internal Server Error" not in r.text


@pytest.mark.parametrize("path", PAGES + JSON)
def test_every_page_renders_on_an_empty_database(client, path):
    assert client.get(path, auth=("me", "pw")).status_code == 200, path


@pytest.mark.parametrize("path", PAGES)
def test_security_headers_on_every_page(client, path):
    r = client.get(path, auth=("me", "pw"))
    for h in HEADERS:
        assert h in r.headers, (path, h)


def test_lab_data_has_every_metric_the_ask_box_can_pick(synced):
    """The model chooses from query.KEYS; the page must actually have those columns."""
    from app.modules.lab import query
    d = synced.get("/lab/data.json", auth=("me", "pw")).json()
    meta = {lvl: {m["key"] for m in d["meta"][lvl]} for lvl in ("runs", "minutes", "days", "bydate")}
    assert set(query.KEYS["runs"]) == meta["runs"] | meta["bydate"]
    assert set(query.KEYS["minutes"]) == meta["minutes"]
    assert set(query.KEYS["days"]) == meta["days"]
    assert d["days"] and all("ran_day" in row for row in d["days"])


def test_public_list_only_names_real_routes():
    real = set(all_routes())
    assert set(PUBLIC) <= real, set(PUBLIC) - real
