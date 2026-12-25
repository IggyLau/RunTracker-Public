"""End-to-end: fake Strava API -> sync -> dashboard / JSON API / webhook."""
import time
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.core import config, db
from app.modules.running import routes, strava


def lap(km, pace):
    return {"distance": km * 1000, "moving_time": km * pace, "elapsed_time": km * pace}


ACTS = {
    101: {"id": 101, "name": "Marathon pace run", "sport_type": "Run", "workout_type": 3, "start_date_local": "2026-03-23T07:00:00Z",
          "laps": [lap(2, 360), lap(10, 315), lap(2, 360), lap(4, 315), lap(2, 360)]},
    102: {"id": 102, "name": "Easy run", "sport_type": "Run", "workout_type": 0, "start_date_local": "2026-03-24T07:00:00Z",
          "laps": [lap(1, 470)] * 7 + [lap(0.3, 470)]},
    103: {"id": 103, "name": "Threshold", "sport_type": "Run", "workout_type": 3, "start_date_local": "2026-03-25T07:00:00Z",
          "laps": [lap(3, 360), lap(2, 270), {"distance": 290, "moving_time": 120, "elapsed_time": 120},
                   lap(2, 271), {"distance": 290, "moving_time": 120, "elapsed_time": 120}, lap(2, 269), lap(2, 360)]},
    104: {"id": 104, "name": "Gym bike", "sport_type": "Ride", "start_date_local": "2026-03-24T07:00:00Z", "laps": []},
}
for a in ACTS.values():
    a["distance"] = sum(l["distance"] for l in a["laps"]) or 20000
    a["moving_time"] = int(sum(l["moving_time"] for l in a["laps"])) or 3600
    a["elapsed_time"] = a["moving_time"]


def fake_api_get(path, params=None):
    if path == "/athlete/activities":
        return [{"id": a["id"], "sport_type": a["sport_type"]} for a in ACTS.values()] if params["page"] == 1 else []
    if path.endswith("/streams"):
        aid = int(path.split("/")[2])
        a = ACTS[aid]
        t, d = [0], [0.0]
        pace = a["laps"][0]["moving_time"] / (a["laps"][0]["distance"] / 1000)
        for _ in range(a["moving_time"]):
            t.append(t[-1] + 1)
            d.append(d[-1] + 1000 / pace)
        return {"time": {"data": t}, "distance": {"data": d}}
    aid = int(path.split("/")[2])
    return ACTS[aid]


@pytest.fixture()
def client(tmp_path, monkeypatch, auth_password_hash):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", auth_password_hash)
    monkeypatch.setattr(config, "STRAVA_CLIENT_ID", "1")
    monkeypatch.setattr(strava, "api_get", fake_api_get)
    db.kv_set(strava.TOKENS_KEY, {"access_token": "x", "refresh_token": "y", "expires_at": time.time() + 3600, "athlete": 7})
    from app.main import app
    return TestClient(app)


def test_requires_password(client):
    assert client.get("/running/").status_code == 401
    assert client.get("/running/", auth=("me", "pw")).status_code == 200


def test_sync_then_dashboard_and_api(client, monkeypatch):
    r = client.post("/running/sync", auth=("me", "pw"), follow_redirects=False)
    assert r.status_code == 303 and "3+new+runs" in r.headers["location"]
    assert db.known_ids() == {101, 102, 103}  # the ride is ignored

    orig = routes.build_weeks
    monkeypatch.setattr(routes, "build_weeks", lambda today=None: orig(date(2026, 3, 29)))
    data = client.get("/running/api/weeks", auth=("me", "pw")).json()
    wk15 = next(w for w in data["weeks"] if w["n"] == 15)
    res = {s["slot"]["id"]: s["result"] for s in wk15["slots"]}
    assert res["Q1"]["activity_id"] == 101 and res["Q1"]["status"] == "done"
    assert res["Q2"]["activity_id"] == 103 and res["Q2"]["status"] == "done"
    assert [e["id"] for e in wk15["easy"]] == [102]

    html = client.get("/running/week?n=15", auth=("me", "pw")).text
    assert "Week 15" in html and "✓" in html
    db.set_extras({101: {"zones": [10, 20, 15, 5, 2]}})  # Garmin zones are stored as JSON
    cal = client.get("/running/calendar?month=2026-03&run=101", auth=("me", "pw")).text
    assert "Splits" in cal and "Q1 · Marathon pace" in cal
    prog = client.get("/running/progress?effort=10k", auth=("me", "pw")).text
    assert "This week" in prog and "Best efforts" in prog and "Marathon prediction" in prog


def test_webhook(client, monkeypatch):
    monkeypatch.setattr(config, "WEBHOOK_VERIFY_TOKEN", "tok")
    monkeypatch.setattr(config, "STRAVA_WEBHOOK_ENABLED", True)
    r = client.get("/running/webhook", params={"hub.mode": "subscribe", "hub.challenge": "abc", "hub.verify_token": "tok"})
    assert r.json() == {"hub.challenge": "abc"}
    assert client.get("/running/webhook", params={"hub.verify_token": "bad"}).status_code == 403
    r = client.post("/running/webhook", json={"object_type": "activity", "object_id": 103, "aspect_type": "create", "owner_id": 7})
    assert r.status_code == 200 and 103 in db.known_ids()
    assert client.post("/running/webhook", json={"object_type": "activity", "object_id": 103, "owner_id": 99}).status_code == 403


def test_raw_purge(client):
    client.post("/running/sync", auth=("me", "pw"))
    with db.connect() as con:
        con.execute("UPDATE run_activities SET fetched_at = 0")
    assert db.purge_raw(7) == 3
    assert len(db.runs_between("2026-03-15", "2026-03-30")) == 3  # derived data kept


def test_calendar_shows_sleep_and_na(client, monkeypatch):
    orig = routes.build_weeks
    monkeypatch.setattr(routes, "build_weeks", lambda today=None: orig(date(2026, 3, 29)))
    # Mar 10 tracked, Mar 11 missing, Mar 12 watch came off (60 min)
    db.upsert_health("2026-03-10", {"sleep_min": 432, "deep_min": 70, "rem_min": 95, "sleep_start": "2026-03-09T23:10:00",
                                    "sleep_end": "2026-03-10T06:30:00", "rhr": 52, "hrv": 61})
    db.upsert_health("2026-03-12", {"sleep_min": 60})
    html = client.get("/running/calendar?month=2026-03", auth=("me", "pw")).text
    assert "7h 12" in html and 'class="sleep-bar"' in html
    assert "deep 70 min" in html and "REM 95 min" in html and "resting HR 52" in html
    assert html.count("No sleep tracked") >= 2  # Mar 11 and Mar 12
    assert '<span class="sleep-t">NA</span>' in html
    # nothing before the first health row (Mar 10) or after "today" (Mar 29): Mar 10..29 = 20 cells
    assert html.count('<div class="sleep') == 20
