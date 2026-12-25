"""Google Health (Fitbit): parsing, OAuth state, and route security."""
import time

import pytest
from fastapi.testclient import TestClient

from app.core import config, db
from app.modules.health import google


@pytest.fixture()
def client(tmp_path, monkeypatch, auth_password_hash):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", auth_password_hash)
    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(config, "GOOGLE_REDIRECT_URI", "https://www.google.com")
    from app.main import app
    return TestClient(app)


def test_parse_sleep_and_daily():
    pts = [{"sleep": {"interval": {"civilStartTime": "2026-11-26T23:10:00", "civilEndTime": "2026-11-27T06:40:00"},
                      "summary": {"minutesAsleep": "412", "minutesAwake": "38",
                                  "stagesSummary": [{"type": "DEEP", "minutes": "61"}, {"type": "REM", "minutes": "95"},
                                                    {"type": "LIGHT", "minutes": "256"}]}}},
           {"sleep": {"interval": {"civilEndTime": "2026-11-27T15:30:00"}, "summary": {"minutesAsleep": "25"}}}]  # nap
    n = google.parse_sleep(pts)
    assert n["2026-11-27"]["sleep_min"] == 412 and n["2026-11-27"]["deep_min"] == 61  # longest one wins
    rhr = google.parse_daily("daily-resting-heart-rate",
                             [{"dailyRestingHeartRate": {"date": {"year": 2026, "month": 11, "day": 27}, "beatsPerMinute": "52"}}])
    assert rhr == {"2026-11-27": 52.0}
    hrv = google.parse_daily("daily-heart-rate-variability",
                             [{"dailyHeartRateVariability": {"date": {"year": 2026, "month": 11, "day": 27},
                                                             "averageHeartRateVariabilityMilliseconds": 61.5}}])
    assert hrv == {"2026-11-27": 61.5}
    temp = google.parse_daily("daily-sleep-temperature-derivations",
                              [{"dailySleepTemperatureDerivations": {"date": "2026-11-27", "nightlyTemperatureCelsius": 34.1,
                                                                     "baselineTemperatureCelsius": 33.8}}])
    assert abs(temp["2026-11-27"] - 0.3) < 1e-9


def test_pasted_address_gives_code_and_state():
    code, state = google.code_from_pasted("https://www.google.com/?state=abc&code=4/0Xyz&scope=x")
    assert code == "4/0Xyz" and state == "abc"


def test_health_routes_need_login(client):
    for path in ["/health/", "/health/google/connect", "/health/google/callback?code=x&state=y",
                 "/health/google/shape?data_type=sleep"]:
        assert client.get(path, follow_redirects=False).status_code == 401, path
    for path in ["/health/google/paste", "/health/google/sync", "/health/google/disconnect"]:
        assert client.post(path, data={"url": "x"}, follow_redirects=False).status_code == 401, path


def test_health_posts_from_other_sites_refused(client):
    for path in ["/health/google/paste", "/health/google/sync", "/health/google/disconnect"]:
        r = client.post(path, auth=("u", "pw"), data={"url": "https://www.google.com/?code=a&state=b"},
                        headers={"sec-fetch-site": "cross-site"}, follow_redirects=False)
        assert r.status_code == 403, path


def test_forged_or_stale_state_rejected(client, monkeypatch):
    called = []
    monkeypatch.setattr(google, "exchange_code", lambda code: called.append(code))
    loc = client.get("/health/google/connect", auth=("u", "pw"), follow_redirects=False).headers["location"]
    assert "googlehealth.sleep.readonly" in loc and "activity_and_fitness" not in loc  # no activity scope
    r = client.post("/health/google/paste", auth=("u", "pw"),
                    data={"url": "https://www.google.com/?state=forged&code=abc"}, follow_redirects=False)
    assert "expired" in r.headers["location"] and not called
    # a forged try uses up the state; a fresh sign-in works once, then never again
    loc = client.get("/health/google/connect", auth=("u", "pw"), follow_redirects=False).headers["location"]
    state = loc.split("state=")[1].split("&")[0]
    ok = client.post("/health/google/paste", auth=("u", "pw"),
                     data={"url": f"https://www.google.com/?state={state}&code=abc"}, follow_redirects=False)
    assert "Connected" in ok.headers["location"] and called == ["abc"]
    again = client.post("/health/google/paste", auth=("u", "pw"),
                        data={"url": f"https://www.google.com/?state={state}&code=abc"}, follow_redirects=False)
    assert "expired" in again.headers["location"]


def test_shape_only_allows_known_types(client):
    assert client.get("/health/google/shape?data_type=../../etc", auth=("u", "pw")).status_code == 404


def test_expired_refresh_token_means_reconnect(client, monkeypatch):
    db.kv_set(google.TOKENS_KEY, {"access_token": "a", "refresh_token": "r", "expires_at": 0})

    class R:
        status_code = 400
    monkeypatch.setattr(google.httpx, "post", lambda *a, **k: R())
    with pytest.raises(google.GoogleNotConnected):
        google.access_token()
    assert not google.is_connected()
