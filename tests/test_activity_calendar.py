"""Non-running activities (rides, gym...) show on the calendar but never count as runs."""
import json
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.core import auth, config, db
from app.modules.running import activities, garmin, routes

AUTH = ("u", "pw")


@pytest.fixture()
def client(tmp_path, monkeypatch, auth_password_hash):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", auth_password_hash)
    auth._fails.clear()
    orig = routes.build_weeks
    monkeypatch.setattr(routes, "build_weeks", lambda today=None: orig(date(2026, 3, 29)))
    from app.main import app
    return TestClient(app)


def seed(id_, day, sport="Run", name="x", dist=10000, secs=3000, hr=None, climb=None):
    db.upsert_run({"id": id_, "start_date_local": f"{day}T07:00:00", "name": name, "sport_type": sport,
                   "workout_type": 0, "distance": dist, "moving_time": secs, "elapsed_time": secs,
                   "average_heartrate": hr, "elev_gain": climb,
                   "pieces": json.dumps([[secs, dist]] if sport == "Run" else []),
                   "pieces_source": "summary", "raw": None, "fetched_at": 0})


def page(c, run=None):
    q = f"&run={run}" if run else ""
    r = c.get(f"/running/calendar?month=2026-03{q}", auth=AUTH)
    assert r.status_code == 200
    return r.text


# ---- labels ----
@pytest.mark.parametrize("key", ["cycling", "road_biking", "mountain_biking"])
@pytest.mark.parametrize("hr,aerobic", [(115.1, True), (116, True), (115, False), (114, False), (None, False)])
def test_aerobic_threshold(key, hr, aerobic):
    a = {"sport_type": key, "average_heartrate": hr}
    assert (activities.label(a) == "Aerobic zone training") is aerobic
    if not aerobic:
        assert activities.label(a) == activities.LABELS[key]


@pytest.mark.parametrize("key", ["strength_training", "motorcycling", "walking"])
def test_non_cycling_never_aerobic(key):
    assert activities.label({"sport_type": key, "average_heartrate": 150}) != "Aerobic zone training"
    assert "motorcycling" not in activities.CYCLING_TYPES


def test_label_mapping_and_fallback():
    assert activities.label({"sport_type": "cycling"}) == "Cycling"
    assert activities.label({"sport_type": "hiit"}) == "HIIT"
    assert activities.label({"sport_type": "lap_swimming"}) == "Pool swim"
    assert activities.label({"sport_type": "other"}) == "Activity"
    assert activities.label({"sport_type": "paddle_boarding_v2"}) == "Paddle boarding v2"
    assert activities.label({"sport_type": ""}) == "Activity"
    assert activities.label({"sport_type": None}) == "Activity"


def test_summary_formats():
    s = activities.summary
    assert s({"moving_time": 2700, "distance": None}) == "45 min"
    assert s({"moving_time": 3900, "distance": 24300}) == "1h 05m · 24.3 km"
    assert s({"moving_time": 1920, "distance": 800}) == "32 min · 800 m"
    assert s({"moving_time": 2700, "distance": 0}) == "45 min"
    assert s({"moving_time": 20, "distance": None}) == "1 min"
    assert s({"moving_time": 3599, "distance": None}) == "1h 00m"
    assert s({"moving_time": None, "distance": None}) == ""


# ---- calendar ----
def test_calendar_shows_labels_and_summary(client):
    seed(1, "2026-03-24", "cycling", "Hill ride", 24300, 3900, hr=116)
    seed(2, "2026-03-25", "cycling", None, 20000, 3600, hr=115)
    seed(3, "2026-03-26", "strength_training", "Gym", None, 2700)
    html = page(client)
    assert "Aerobic zone training" in html and "1h 05m · 24.3 km" in html
    assert "Cycling" in html and "45 min" in html
    assert html.count("Aerobic zone training") == 1
    assert 'class="run act' in html
    assert "None km" not in html and "0.0<span" not in html


def test_month_header_counts_runs_only(client):
    seed(1, "2026-03-24", "Run", dist=10000)
    seed(2, "2026-03-25", "cycling", dist=50000, secs=7200)
    seed(3, "2026-03-26", "strength_training", dist=None)
    html = page(client)
    assert "1 run · 10.0 km" in html


def test_non_run_detail_has_no_run_ui(client):
    seed(2, "2026-03-25", "cycling", "Spin", 20000, 3600, hr=120, climb=150)
    seed(1, "2026-03-24", "Run", "Real run")
    html = page(client, 2)
    assert 'aria-label="Activity details"' in html and "<h2>Spin</h2>" in html
    assert "Avg HR" in html and "Climb" in html
    for s in ["Splits", "Set as", "Matched runs", "Pace", "Counted as", "Outside the plan", "Sections", "Cadence"]:
        assert s not in html.split('aria-label="Activity details"')[1].split("</aside>")[0], s
    run = page(client, 1)
    for s in ["Splits", "Set as", "Matched runs", "Pace", 'aria-label="Run details"']:
        assert s in run, s


def test_non_run_detail_survives_missing_fields(client):
    seed(3, "2026-03-26", "strength_training", None, None, 2700)
    html = page(client, 3)
    assert "Strength training" in html and "Distance" not in html and "Avg HR" not in html


def test_names_and_unknown_types_are_escaped(client):
    seed(1, "2026-03-24", "<script>alert(1)</script>", "<script>alert(2)</script>", None, 600)
    for html in (page(client), page(client, 1)):
        assert "<script>alert" not in html


def test_assigning_a_non_run_is_404(client):
    seed(2, "2026-03-25", "cycling", "Spin")
    assert client.post("/running/runs/2/assign", data={"slot": "easy"}, auth=AUTH).status_code == 404


def test_other_views_ignore_rides(client):
    seed(1, "2026-03-24", "Run")
    def body(u):  # the page's data-version stamp changes with any new row
        return re.sub(r'version = "\w+"', "", client.get(u, auth=AUTH).text)

    base = {u: body(u) for u in ["/running/week?n=15", "/running/progress", "/lab/data.json"]}
    base["api"] = client.get("/running/api/weeks", auth=AUTH).json()
    seed(2, "2026-03-25", "cycling", "Spin", 40000, 7200, hr=140)
    assert client.get("/running/api/weeks", auth=AUTH).json() == base["api"]
    for u in ["/running/week?n=15", "/running/progress", "/lab/data.json"]:
        assert body(u) == base[u], u


def test_garmin_sync_message(client, monkeypatch):
    monkeypatch.setattr(garmin, "sync", lambda since: {"new": 3})
    r = client.post("/running/garmin/sync", auth=AUTH, follow_redirects=False)
    assert r.headers["location"] == "/running/?msg=Garmin:+3+new+activities"


def test_missing_duration_is_never_made_up(client):
    """Garmin can leave the duration out; it's stored as 0."""
    assert activities.summary({"moving_time": 0, "distance": 5000}) == "5.0 km"
    seed(2, "2026-03-25", "cycling", "Spin", 20000, 0)
    panel = page(client, 2).split('aria-label="Activity details"')[1].split("</aside>")[0]
    assert "<dt>Time</dt>" not in panel and "20.00 km" in panel
