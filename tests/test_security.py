"""Security checks that run with every test pass (the 'red team' basics)."""
import re
import time
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from app.core import auth, config, db
from app.modules.running import strava

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def app_client(tmp_path, monkeypatch, auth_password_hash):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "s.db")
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", auth_password_hash)
    monkeypatch.setattr(config, "STRAVA_CLIENT_ID", "1")
    auth._fails.clear()
    from app.main import app
    return app


def test_every_page_needs_login(app_client):
    c = TestClient(app_client)
    for path in ["/running/", "/running/api/weeks", "/running/connect", "/running/callback?code=x&state=y"]:
        assert c.get(path, follow_redirects=False).status_code == 401, path
    assert c.post("/running/sync", follow_redirects=False).status_code == 401
    assert c.post("/running/garmin/sync", follow_redirects=False).status_code == 401
    for path in ["/running/calendar", "/running/week", "/running/week?n=15&edit=Q1", "/running/progress",
                 "/running/week?n=15&suggest=Q2"]:
        assert c.get(path, follow_redirects=False).status_code == 401, path
    assert c.post("/running/runs/1/assign", data={"slot": "Q1"}, follow_redirects=False).status_code == 401
    assert c.post("/running/week/15/slots/Q1", data={"reps": "1"}, follow_redirects=False).status_code == 401
    assert c.post("/autosync", follow_redirects=False).status_code == 401
    assert c.post("/lab/warm", follow_redirects=False).status_code == 401
    assert c.post("/lab/ask", json={"question": "hi there"}, follow_redirects=False).status_code == 401


def test_argon2id_password_is_verified_but_hash_is_not_a_password(app_client, monkeypatch):
    encoded = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1).hash("new-password")
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", encoded)
    c = TestClient(app_client)
    assert c.get("/running/", auth=("me", "new-password")).status_code == 200
    assert c.get("/running/", auth=("me", encoded)).status_code == 401


def test_plaintext_only_config_fails_closed_even_on_localhost(app_client, monkeypatch):
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", None)
    monkeypatch.setattr(config, "LEGACY_PASSWORD_CONFIGURED", True)
    c = TestClient(app_client)
    assert c.get("/running/").status_code == 403
    assert c.get("/running/", auth=("me", "pw")).status_code == 403


@pytest.mark.parametrize("encoded", ["pw", "$argon2id$v=19$invalid"])
def test_invalid_password_hash_fails_closed(app_client, monkeypatch, encoded):
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", encoded)
    response = TestClient(app_client).get("/running/", auth=("me", "pw"))
    assert response.status_code == 403
    assert encoded not in response.text


def test_no_password_means_localhost_only(app_client, monkeypatch):
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", None)
    monkeypatch.setattr(config, "LEGACY_PASSWORD_CONFIGURED", False)
    assert TestClient(app_client).get("/running/").status_code == 200
    remote = TestClient(app_client, client=("203.0.113.9", 5555))
    assert remote.get("/running/").status_code == 403
    # tailscale serve proxies from 127.0.0.1: without a password that must not count as local
    local = TestClient(app_client)
    assert local.get("/running/", headers={"Tailscale-User-Login": "x@example.com"}).status_code == 403
    assert local.get("/running/", headers={"X-Forwarded-For": "100.64.0.2"}).status_code == 403
    # DNS rebinding: a foreign hostname pointed at 127.0.0.1 is not local use
    assert local.get("/running/", headers={"Host": "rebind.attacker.example"}).status_code == 403
    assert local.get("/running/", headers={"Host": "localhost:8000"}).status_code == 200


def test_concurrent_checks_respect_the_remaining_login_budget(app_client, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    c = TestClient(app_client)
    for _ in range(auth.MAX_FAILS - 1):
        assert c.get("/running/", auth=("me", "wrong")).status_code == 401
    started, finish = Event(), Event()
    verify = auth._password_hasher.verify

    def paused_verify(encoded, candidate):
        if candidate == "last-wrong":
            started.set()
            assert finish.wait(5)
        return verify(encoded, candidate)

    monkeypatch.setattr(auth._password_hasher.__class__, "verify",
                        lambda self, encoded, candidate: paused_verify(encoded, candidate))
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(c.get, "/running/", auth=("me", "last-wrong"))
        try:
            assert started.wait(5)
            assert c.get("/running/", auth=("me", "pw")).status_code == 503
        finally:
            finish.set()
        assert pending.result().status_code == 401
    assert c.get("/running/", auth=("me", "pw")).status_code == 429


def test_wrong_passwords_lock_out(app_client):
    c = TestClient(app_client)
    for _ in range(auth.MAX_FAILS):
        assert c.get("/running/", auth=("me", "wrong")).status_code == 401
    assert c.get("/running/", auth=("me", "pw")).status_code == 429  # locked even with the right one
    # each tailnet device is counted separately behind tailscale serve
    assert c.get("/running/", auth=("me", "pw"), headers={"X-Forwarded-For": "100.64.0.7"}).status_code == 200
    # faking an earlier hop doesn't dodge the lockout: the proxy's last entry counts
    for _ in range(auth.MAX_FAILS):
        c.get("/running/", auth=("me", "x"), headers={"X-Forwarded-For": "1.2.3.4, 100.64.0.9"})
    assert c.get("/running/", auth=("me", "pw"), headers={"X-Forwarded-For": "5.6.7.8, 100.64.0.9"}).status_code == 429


def test_api_docs_not_public(app_client):
    c = TestClient(app_client)
    for path in ["/docs", "/redoc", "/openapi.json"]:
        assert c.get(path).status_code == 404


def test_security_headers(app_client):
    r = TestClient(app_client).get("/healthz")
    for h in ["Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options", "Strict-Transport-Security"]:
        assert h in r.headers


def test_oauth_state_required(app_client):
    c = TestClient(app_client)
    r = c.get("/running/callback?code=abc&scope=activity:read_all&state=forged", auth=("u", "pw"))
    assert r.status_code == 400
    good = strava.new_state()
    assert strava.check_state(good) is True
    assert strava.check_state(good) is False  # one use only


def test_webhook_off_unless_enabled(app_client):
    """Strava can't reach it behind Tailscale, so by default nobody can forge events."""
    c = TestClient(app_client)
    assert c.post("/running/webhook", json={"aspect_type": "delete", "object_id": 1, "owner_id": 1}).status_code == 404
    assert c.get("/running/webhook", params={"hub.verify_token": "change-me", "hub.challenge": "x"}).status_code == 404


def test_webhook_rejects_wrong_token_and_other_athletes(app_client, monkeypatch):
    monkeypatch.setattr(config, "STRAVA_WEBHOOK_ENABLED", True)
    c = TestClient(app_client)
    assert c.post("/running/webhook", content=b"[1]", headers={"content-type": "application/json"}).status_code == 400
    assert c.post("/running/webhook", content=b"not json", headers={"content-type": "application/json"}).status_code == 400
    assert c.get("/running/webhook", params={"hub.verify_token": "nope", "hub.challenge": "x"}).status_code == 403
    db.kv_set(strava.TOKENS_KEY, {"access_token": "a", "refresh_token": "b", "expires_at": time.time() + 99, "athlete": 1})
    assert c.post("/running/webhook", json={"object_type": "activity", "object_id": 5, "owner_id": 2}).status_code == 403


def test_activity_names_are_escaped(app_client, monkeypatch):
    """A run named <script> must not run as code on the dashboard (XSS)."""
    import json
    db.upsert_run({"id": 9, "start_date_local": "2026-03-23T07:00:00Z", "name": "<script>alert(1)</script>",
                   "sport_type": "Run", "workout_type": 0, "distance": 5000, "moving_time": 1800, "elapsed_time": 1800,
                   "pieces": json.dumps([[1800, 5000]]), "pieces_source": "summary", "raw": None, "fetched_at": 0})
    html = TestClient(app_client).get("/running/?msg=<script>x</script>", auth=("u", "pw")).text
    assert "<script>alert(1)</script>" not in html and "<script>x</script>" not in html


def test_no_secrets_committed():
    pattern = re.compile(r"(client_secret|access_token|refresh_token|password)\s*[=:]\s*['\"]?[A-Za-z0-9_\-]{16,}", re.I)
    for f in ROOT.rglob("*"):
        if f.is_file() and f.suffix in {".py", ".json", ".md", ".html", ".yaml", ".yml", ".toml", ".txt"} and ".venv" not in f.parts:
            assert not pattern.search(f.read_text(errors="ignore")), f"possible secret in {f}"
    assert ".env" in (ROOT / ".dockerignore").read_text()
    assert ".env" in (ROOT / ".gitignore").read_text()


def _run(id_, day):
    import json
    db.upsert_run({"id": id_, "start_date_local": f"{day}T07:00:00", "name": "r", "sport_type": "Run", "workout_type": 0,
                   "distance": 10000, "moving_time": 3000, "elapsed_time": 3000, "pieces": json.dumps([[3000, 10000]]),
                   "pieces_source": "summary", "raw": None, "fetched_at": 0})


def test_form_posts_from_other_sites_refused(app_client):
    """The browser re-sends the saved password to this site, so another site's form could post here (CSRF)."""
    _run(5, "2026-03-25")
    c = TestClient(app_client)
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                    {"Origin": "null"}, {"Origin": "http://testserver", "Sec-Fetch-Site": "cross-site"}):
        for path, data in [("/running/runs/5/assign", {"slot": "Q1"}), ("/running/week/15/slots/Q1", {"reps": "1"}),
                           ("/running/sync", {}), ("/running/garmin/sync", {}), ("/autosync", {})]:
            r = c.post(path, data=data, headers=headers, auth=("u", "pw"), follow_redirects=False)
            assert r.status_code == 403, (path, headers)
    ok = c.post("/running/runs/5/assign", data={"slot": "Q1"}, headers={"Origin": "http://testserver"},
                auth=("u", "pw"), follow_redirects=False)
    assert ok.status_code == 303
    # Safari/WebKit: same-site form posts carry "Origin: null" (no-referrer policy) plus Sec-Fetch-Site
    ok = c.post("/running/runs/5/assign", data={"slot": "Q1"}, headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"},
                auth=("u", "pw"), follow_redirects=False)
    assert ok.status_code == 303


def test_assign_and_edit_validate_input(app_client):
    _run(5, "2026-03-25")
    c = TestClient(app_client)
    post = lambda path, data: c.post(path, data=data, auth=("u", "pw"), follow_redirects=False)
    assert post("/running/runs/5/assign", {"slot": "RACE"}).status_code == 400   # no race in week 15
    assert post("/running/runs/5/assign", {"slot": "<script>"}).status_code == 400
    assert post("/running/runs/999/assign", {"slot": "Q1"}).status_code == 404
    assert post("/running/week/15/slots/NOPE", {"reps": "1"}).status_code == 404
    assert post("/running/week/13/slots/RACE", {"reps": "1"}).status_code == 404  # races aren't editable
    r = post("/running/week/15/slots/Q1", {"reps": "999", "amount": "3", "unit": "km", "zone": "E", "rest": ""})
    assert r.status_code == 303 and "err=" in r.headers["location"]


def test_edited_session_text_is_escaped(app_client):
    c = TestClient(app_client)
    c.post("/running/week/15/slots/Q2", auth=("u", "pw"), data={
        "reps": ["3"], "amount": ["3.2"], "unit": ["km"], "zone": ["T"], "rest": ["<img src=x onerror=alert(1)>"]})
    html = c.get("/running/week?n=15", auth=("u", "pw")).text
    assert "<img src=x" not in html and "&lt;img" in html


def test_progress_page_escapes_and_ignores_bad_input(app_client):
    c = TestClient(app_client)
    r = c.get("/running/progress?effort=<img src=x onerror=alert(1)>", auth=("u", "pw"))
    assert r.status_code == 200 and "<img src=x" not in r.text
    assert 'class="chip-btn on" href="/running/progress?effort=5k' in r.text  # unknown distance falls back


def test_suggest_param_is_safe(app_client):
    c = TestClient(app_client)
    r = c.get("/running/week?n=15&suggest=<img src=x onerror=alert(1)>", auth=("u", "pw"))
    assert r.status_code == 200 and "<img src=x" not in r.text
    ok = c.get("/running/week?n=15&suggest=Q2", auth=("u", "pw")).text
    assert "Use this" in ok and ok.count('class="idea"') == 3


def test_ref_hr_setting_needs_login_same_origin_and_valid_value(app_client):
    from fastapi.testclient import TestClient
    c = TestClient(app_client)
    assert c.post("/running/settings/ref-hr", data={"bpm": 145}, follow_redirects=False).status_code in (401, 403)


def test_ref_hr_setting_validates_and_refuses_other_sites(app_client):
    from fastapi.testclient import TestClient
    from app.modules.running import progress
    c = TestClient(app_client)
    assert c.post("/running/settings/ref-hr", auth=("u", "pw"), data={"bpm": 145},
                  headers={"sec-fetch-site": "cross-site"}, follow_redirects=False).status_code == 403
    assert c.post("/running/settings/ref-hr", auth=("u", "pw"), data={"bpm": 999}, follow_redirects=False).status_code == 400
    assert c.post("/running/settings/ref-hr", auth=("u", "pw"), data={"bpm": 145}, follow_redirects=False).status_code == 303
    assert progress.ref_hr() == 145
    assert abs(progress.pace_at(0.0125) - 60000 / (0.0125 * 145)) < 1e-9
