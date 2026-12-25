"""Lab: metrics are sane, routes need login."""
import pytest
from fastapi.testclient import TestClient

from app.core import config
from app.modules.lab import metrics


@pytest.fixture()
def client(tmp_path, monkeypatch, auth_password_hash):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "APP_PASSWORD_HASH", auth_password_hash)
    from app.main import app
    return TestClient(app)


def _run(i, pace=330, cad=170, hr=145, mins=50):
    n = mins * 6  # 10 s pieces
    return {"id": i, "start_date_local": f"2026-11-{10 + i:02d}T07:30:00", "distance": n * 10 / pace * 1000,
            "moving_time": n * 10, "average_heartrate": hr, "elev_gain": 20,
            "pieces": [[10, 1000 / pace * 10]] * n, "hr": [hr] * n, "cad": [cad] * n, "alt": [50.0] * n}


def test_build_rows_and_cadence_stride():
    d = metrics.build([_run(1), _run(2, cad=180)], {}, [{"date": "2026-11-11", "sleep_min": 420, "hrv": 60}])
    r = d["runs"][0]
    assert r["cad"] == 170 and abs(r["stride"] - (1000 / 330) / (170 / 60)) < 0.02
    assert r["hour"] == 7.5 and r["drift"] == 0
    assert d["minutes"] and all(m["t"] > metrics.WARMUP_MIN for m in d["minutes"])
    assert d["runs"][1]["km7"] > 0 and d["has_health"]


def test_walking_minutes_left_out():
    d = metrics.build([_run(1, cad=120)], {}, [])
    assert d["minutes"] == []


def test_lab_routes_need_login(client):
    for path in ["/lab/", "/lab/data.json"]:
        assert client.get(path).status_code == 401, path


def test_lab_page_and_data_render(client):
    assert client.get("/lab/", auth=("u", "pw")).status_code == 200
    d = client.get("/lab/data.json", auth=("u", "pw")).json()
    assert set(d) >= {"runs", "minutes", "days", "meta"}


def test_short_runs_and_untracked_nights_left_out():
    short = _run(3, mins=5)  # about 0.9 km
    health = [{"date": "2026-11-11", "sleep_min": 420, "hrv": 60},
              {"date": "2026-11-12", "sleep_min": 40, "hrv": 30},   # watch came off: not a real night
              {"date": "2026-11-14", "sleep_min": None, "rhr": 50}]  # no sleep tracked at all
    d = metrics.build([_run(1), _run(2), short], {}, health)
    assert [r["id"] for r in d["runs"]] == [1, 2]
    assert all(m["run"] != 3 for m in d["minutes"])
    by_day = {x["date"]: x for x in d["days"]}
    assert by_day["2026-11-11"]["hrv"] == 60
    assert by_day.get("2026-11-12", {}).get("hrv") is None and by_day.get("2026-11-14", {}).get("rhr") is None
    assert by_day["2026-11-13"]["km_day"] > 0  # the short run's km still count as training


def test_regression_recovers_a_planted_effect_and_holds_confounders():
    import random
    from app.modules.lab import insights
    rnd = random.Random(1)
    rows = []
    for i in range(80):
        heat = rnd.uniform(10, 32)
        sleep = rnd.gauss(0, 50) - 0.8 * (heat - 20)  # hotter nights, less sleep: a confounder
        y = 2.0 * heat + rnd.gauss(0, 8)               # only heat really matters
        rows.append({"y": y, "sleep": sleep, "heat": heat})
    m = insights.ols(rows, "y", ["sleep", "heat"])
    assert m["n"] == 80
    assert m["coef"]["heat"]["lo"] < 2.0 < m["coef"]["heat"]["hi"]
    assert m["coef"]["sleep"]["lo"] < 0 < m["coef"]["sleep"]["hi"]  # no fake sleep effect once heat is held


def test_insight_cards_are_honest_about_small_samples():
    from app.modules.lab import insights
    lab = metrics.build([_run(1), _run(2)], {}, [])
    cards = insights.answer(lab)
    assert cards and all(c["status"] == "too_few" for c in cards)  # no Fitbit data: body questions skipped
    assert {c["id"] for c in cards} == {"heat"}


def test_fitness_fatigue_form():
    from datetime import date
    from app.modules.running import load
    runs = [{"start_date_local": "2026-10-01T07:00:00", "load": 100.0}]
    s = load.daily(runs, date(2026, 10, 1), date(2026, 10, 31))
    assert s[0]["fitness"] == 0 and s[1]["fatigue"] > s[1]["fitness"] > 0  # values go INTO the day
    assert s[1]["form"] < 0 and s[-1]["fatigue"] < s[1]["fatigue"]         # fatigue fades faster
    assert s[-1]["fitness"] > s[-1]["fatigue"]                            # a month later you're fresh (crossover is about day 17)


def test_baselines_compare_with_your_own_usual():
    from datetime import date, timedelta
    hmap = {}
    for i in range(30):
        d = (date(2026, 11, 1) + timedelta(days=i)).isoformat()
        hmap[d] = {"sleep_min": 420, "hrv": 60, "rhr": 50}
    last = date(2026, 11, 30)
    hmap[last.isoformat()] = {"sleep_min": 360, "hrv": 60, "rhr": 54}
    b = metrics.baselines(hmap, last)
    assert b["sleep_vs"] == -60 and b["rhr_vs"] == 4
    assert b["debt3"] == 60          # 60 min short over the last 3 nights
    assert abs(b["hrv_vs"]) < 0.01   # weekly HRV unchanged
    assert metrics.baselines({}, last) == {"sleep_vs": None, "debt3": None, "hrv_vs": None, "rhr_vs": None}


def test_hard_runs_found_from_the_run_itself():
    assert metrics.is_hard({"aero_te": 4.5, "zones": [5, 10, 30, 5, 0]}, "")       # Training Effect alone
    assert metrics.is_hard({"aero_te": 2.5, "zones": [0, 10, 30, 15, 6]}, "")      # 21 min in zones 4-5
    assert not metrics.is_hard({"aero_te": 2.7, "zones": [5, 40, 10, 2, 0]}, "")
    assert metrics.is_hard({}, "Q1")


def test_weather_sends_rounded_location_and_averages_run_hours(monkeypatch):
    from app.modules.running import weather
    seen = {}

    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {"hourly": {"time": ["2026-10-01T07:00", "2026-10-01T08:00", "2026-10-01T09:00"],
                               "temperature_2m": [14.0, 16.0, 30.0], "relative_humidity_2m": [80, 70, 20],
                               "apparent_temperature": [13.0, 15.0, 31.0]}}

    def fake_get(url, params, timeout):
        seen.update(params)
        return R()
    monkeypatch.setattr(weather.httpx, "get", fake_get)
    out = weather.for_runs([{"activityId": 1, "startLatitude": 10.123456, "startLongitude": 20.987654,
                             "startTimeLocal": "2026-10-01 07:30:00", "duration": 3600, "activityType": {"typeKey": "running"}}])
    assert seen["latitude"] == 10.12 and seen["longitude"] == 20.99   # about 1 km, not the exact spot
    assert out[1]["temp_c"] == 15.0 and out[1]["feels_c"] == 14.0      # 07:00 and 08:00 only


def test_days_know_whether_you_ran():
    d = metrics.build([_run(1), _run(3)], {}, [{"date": "2026-11-11", "sleep_min": 420}])
    ran = {r["date"]: r["ran_day"] for r in d["days"]}
    assert ran["2026-11-11"] == 1 and ran["2026-11-12"] == 0 and ran["2026-11-13"] == 1
