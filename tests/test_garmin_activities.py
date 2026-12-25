"""Garmin sync keeps every activity; only runs reach run analytics."""
from datetime import date

import pytest

from app.core import config, db
from app.modules.running import garmin, weather
from app.modules.running.analysis import match_week
from app.modules.running.plan import Plan


@pytest.fixture(autouse=True)
def tmpdb(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")


def summ(i, key, day="2026-03-24", **kw):
    at = {"typeKey": key} if key else None
    return {"activityId": i, "activityName": f"a{i}", "startTimeLocal": f"{day} 07:00:00", "activityType": at,
            "distance": 5000.0, "duration": 1500.0, "movingDuration": 1490.0, "elapsedDuration": 1510.0,
            "startLatitude": 10.0, "startLongitude": 20.0, "endLatitude": 10.0, "endLongitude": 20.0, **kw}


def streams(n=300):
    t = [float(i) for i in range(n)]
    return ({"laps": []}, {"time": {"data": t}, "distance": {"data": [3.0 * i for i in t]},
                           "heartrate": {"data": [150.0] * n}, "cadence": {"data": [85.0] * n},
                           "altitude": {"data": [10.0] * n}})


@pytest.fixture
def fake(monkeypatch):
    """No network: FIT downloads are counted, weather and routes are recorded."""
    c = {"fit": [], "weather": [], "routes": [], "acts": []}
    monkeypatch.setattr(garmin, "download_fit", lambda i: c["fit"].append(i) or b"")
    monkeypatch.setattr(garmin, "parse_fit", lambda b: streams())
    monkeypatch.setattr(garmin, "list_activities", lambda since: list(c["acts"]))
    real = garmin.group_routes
    monkeypatch.setattr(garmin, "group_routes", lambda a: c["routes"].append([x["activityId"] for x in a]) or real(a))
    monkeypatch.setattr(weather, "for_runs", lambda a: c["weather"].append([x["activityId"] for x in a]) or {})
    return c


def test_list_activities_pages_and_keeps_all_types(monkeypatch):
    starts = []

    def get(path, params=None, accept=""):
        starts.append(params["start"])
        n = 100 if params["start"] == 0 else 3
        class R:
            def json(self): return [summ(params["start"] + i, "cycling" if i % 2 else "running") for i in range(n)]
        return R()
    monkeypatch.setattr(garmin, "_get", get)
    acts = garmin.list_activities("2026-01-01")
    assert starts == [0, 100] and len(acts) == 103
    assert {a["activityType"]["typeKey"] for a in acts} == {"cycling", "running"}
    assert all(a["activityType"]["typeKey"] == "running" for a in garmin.list_runs("2026-01-01"))


def test_sport_type_maps_runs_and_keeps_raw_keys():
    assert garmin.sport_type(summ(1, "trail_running")) == "TrailRun"
    assert garmin.sport_type(summ(1, "strength_training")) == "strength_training"
    assert garmin.sport_type(summ(1, None)) == "other"
    assert garmin.sport_type({"activityType": {"typeKey": None}}) == "other"


def test_store_run_downloads_fit(fake):
    garmin.store(summ(1, "running"))
    r = db.get_run(1)
    assert fake["fit"] == [1] and r["sport_type"] == "Run"
    assert r["pieces"] and r["pieces_source"].startswith("garmin-") and r["hr"]


def test_store_non_run_never_downloads(fake, monkeypatch):
    def boom(i): raise AssertionError("FIT download for a non-run")
    monkeypatch.setattr(garmin, "download_fit", boom)
    garmin.store(summ(2, "cycling", averageHR=130.0, elevationGain=88.0))
    garmin.store(summ(3, "strength_training", distance=None, movingDuration=4.0, duration=3000.0))
    garmin.store(summ(4, None, distance=None))
    a, s, o = (db.get_activity(i) for i in (2, 3, 4))
    assert a["sport_type"] == "cycling" and a["pieces"] == [] and a["pieces_source"] is None
    assert a["average_heartrate"] == 130.0 and a["elev_gain"] == 88.0 and a["hr"] is None
    assert a["moving_time"] == 1500 and a["elapsed_time"] == 1510 and a["workout_type"] is None
    assert s["distance"] is None and s["moving_time"] == 3000 and s["average_heartrate"] is None
    assert o["sport_type"] == "other"


def test_second_sync_adds_nothing(fake):
    fake["acts"] += [summ(1, "running"), summ(2, "cycling")]
    assert garmin.sync("2026-01-01") == {"new": 2}
    n = len(fake["fit"])
    assert garmin.sync("2026-01-01") == {"new": 0} and len(fake["fit"]) == n == 1
    assert garmin.sync("2026-01-01", regrade=True) == {"new": 2}


def test_type_correction_is_stored_again(fake):
    fake["acts"] += [summ(1, "cycling"), summ(2, "running")]
    garmin.sync("2026-01-01")
    fake["acts"][:] = [summ(1, "running"), summ(2, "cycling")]
    assert garmin.sync("2026-01-01") == {"new": 2}
    assert db.get_run(1)["sport_type"] == "Run" and db.get_run(2) is None
    assert db.get_activity(2)["sport_type"] == "cycling"
    assert fake["fit"] == [2, 1]


def test_weather_and_routes_get_runs_only(fake):
    fake["acts"] += [summ(1, "running"), summ(2, "cycling"), summ(3, "running", day="2026-03-25")]
    garmin.sync("2026-01-01")
    assert fake["weather"] == [[1, 3]] and fake["routes"] == [[1, 3]]
    with db.connect() as con:  # the ride has the same start and end as the runs
        assert con.execute("SELECT route FROM run_activities WHERE id = 2").fetchone()[0] is None
    assert db.get_run(1)["route"] == 1 and db.get_run(3)["route"] == 1


def test_set_routes_leaves_non_runs_alone(fake):
    garmin.store(summ(2, "cycling"))
    db.set_routes({2: 2})
    assert db.get_activity(2)["route"] is None


def test_run_queries_exclude_non_runs(fake):
    for s in (summ(1, "running"), summ(2, "cycling"), summ(3, "yoga")):
        garmin.store(s)
    db.upsert_run({"id": 4, "start_date_local": "2026-03-24T08:00:00", "pieces": "[]", "fetched_at": 0})  # old NULL type
    d = ("2026-03-24", "2026-03-24")
    assert [r["id"] for r in db.runs_between(*d)] == [1, 4]
    assert [r["id"] for r in db.activities_between(*d)] == [1, 2, 3, 4]
    assert {r["id"] for r in db.runs_with_hr("2026-03-01")} == {1, 4}
    assert db.missing_weather_ids() == {1, 4}
    assert db.get_run(2) is None and db.get_run(4)["id"] == 4 and db.get_activity(2)["id"] == 2
    assert db.known_types() == {1: "Run", 2: "cycling", 3: "yoga", 4: None}
    assert db.known_ids() == {1, 2, 3, 4}


def test_is_run():
    assert db.RUN_TYPES == ("Run", "TrailRun", "VirtualRun")
    assert db.is_run({"sport_type": "TrailRun"}) and db.is_run({"sport_type": None})
    assert not db.is_run({"sport_type": "cycling"})


def test_match_week_counts_only_run_km():
    plan = Plan.load()
    wk = plan.week_for(date(2026, 3, 25))
    def act(i, t, d): return {"id": i, "start_date_local": "2026-03-24T07:00:00", "distance": d, "moving_time": 3000,
                              "sport_type": t, "workout_type": None, "pieces": [[3000, d]]}
    res = match_week(wk, [act(1, "Run", 8000), act(2, "cycling", 40000)], plan, today=date(2026, 3, 30))
    assert res.km == pytest.approx(8.0)


def test_type_correction_changes_the_page_version(fake):
    """The open page only redraws when data_version moves."""
    fake["acts"] += [summ(1, "walking")]
    garmin.sync("2026-01-01")
    v = db.data_version()
    fake["acts"][:] = [summ(1, "hiking")]
    garmin.sync("2026-01-01")
    assert db.data_version() != v
