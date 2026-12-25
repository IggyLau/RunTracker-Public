from datetime import date

import pytest

from app.modules.running.analysis import (
    build_pieces, grade_quality, is_autolap, match_week, pieces_from_streams, plan_progress, to_blocks, vdot,
    week_left,
)
from app.modules.running.plan import Plan

PLAN = Plan.load()


def lap(km, pace_s):
    return {"distance": km * 1000, "moving_time": km * pace_s, "elapsed_time": km * pace_s}


def jog(seconds, pace_s=420):
    return {"distance": seconds / pace_s * 1000, "moving_time": seconds, "elapsed_time": seconds}


def act(id_, day, laps, wt=0, name="Run"):
    dist = sum(l["distance"] for l in laps)
    mt = sum(l["moving_time"] for l in laps)
    detail = {"laps": laps, "distance": dist, "moving_time": mt}
    pieces, _ = build_pieces(detail, None)
    return {"id": id_, "start_date_local": f"{day}T07:00:00", "distance": dist, "moving_time": int(mt),
            "sport_type": "Run", "workout_type": wt, "pieces": [list(p) for p in pieces], "name": name}


def test_plan_weeks_line_up_with_calendar():
    assert PLAN.week_for(date(2026, 3, 26)).n == 15
    assert PLAN.week_for(date(2026, 4, 11)).n == 13
    assert PLAN.week_for(date(2026, 7, 5)).n == 1  # weeks run Mon-Sun; race is the last day of week 1
    assert PLAN.week_for(date(2026, 3, 22)).n == 16 and PLAN.week_for(date(2026, 3, 23)).n == 15
    assert PLAN.target_pace("M", date(2026, 4, 19))[0] == 310


def test_autolap_detection():
    assert is_autolap([lap(1, 300)] * 5 + [lap(0.4, 300)])
    assert not is_autolap([lap(3, 360), lap(2, 270), jog(120), lap(2, 270)])


def test_threshold_session_graded_ok():
    # week 15 Q2: 3 x 2 km T, 2 min rest
    laps = [lap(6.5, 360)] + [x for _ in range(3) for x in (lap(2, 271), jog(120))] + [lap(3, 360)]
    slot = PLAN.week_for(date(2026, 3, 25)).slots[1]
    r = grade_quality(slot, build_pieces({"laps": laps}, None)[0], date(2026, 3, 25), PLAN)
    assert r.status == "done", r.summary
    assert r.zones[0].reps == 3


def test_too_slow_and_too_fast_flagged():
    slot = PLAN.week_for(date(2026, 3, 25)).slots[1]
    slow = [lap(3, 360)] + [x for _ in range(3) for x in (lap(2, 281), jog(120))]
    fast = [lap(3, 360)] + [x for _ in range(3) for x in (lap(2, 255), jog(120))]
    assert grade_quality(slot, build_pieces({"laps": slow}, None)[0], date(2026, 3, 25), PLAN).zones[0].status == "slow"
    assert grade_quality(slot, build_pieces({"laps": fast}, None)[0], date(2026, 3, 25), PLAN).zones[0].status == "fast"


def test_autolap_run_uses_streams():
    # 1 km auto-laps hide the reps; streams show 5 x 1.5 km @ 4:22 with 2:30 jogs
    t, d = [0.0], [0.0]

    def add(seconds, pace):
        for _ in range(int(seconds)):
            t.append(t[-1] + 1)
            d.append(d[-1] + 1000 / pace)

    add(18 * 60, 360)
    for _ in range(5):
        add(1.5 * 262, 262)
        add(150, 420)
    add(18 * 60, 360)
    laps = [lap(1, 330)] * 12 + [lap(0.5, 330)]  # what auto-lap would give, roughly
    pieces, src = build_pieces({"laps": laps}, {"time": {"data": t}, "distance": {"data": d}})
    assert src == "streams"
    slot = PLAN.week_for(date(2026, 4, 29)).slots[1]  # week 10: 5 x 1.5 km @ 10k pace
    r = grade_quality(slot, pieces, date(2026, 4, 29), PLAN)
    assert r.status == "done", r.summary
    assert r.zones[0].km == pytest.approx(7.5, abs=0.3)


def test_week_matching_assigns_q1_q2_and_easy():
    wk = PLAN.week_for(date(2026, 3, 25))  # week 15
    acts = [
        act(1, "2026-03-23", [lap(2, 360), lap(10, 315), lap(2, 360), lap(4, 315), lap(2, 360)], wt=3),  # Q1
        act(2, "2026-03-24", [lap(9, 362)]),
        act(3, "2026-03-25", [lap(6.5, 360)] + [x for _ in range(3) for x in (lap(2, 269), jog(120))] + [lap(3, 360)]),  # Q2
        act(4, "2026-03-26", [lap(11, 480)]),  # slow run, 88 min -> over cap
        act(5, "2026-03-27", [lap(8, 320)]),  # too quick for easy
    ]
    res = match_week(wk, acts, PLAN, today=date(2026, 3, 30))
    got = {slot["id"]: r for slot, r in res.slots}
    assert got["Q1"].activity_id == 1 and got["Q1"].status == "done", got["Q1"].summary
    assert got["Q2"].activity_id == 3 and got["Q2"].status == "done", got["Q2"].summary
    easy = {e["id"]: e for e in res.easy}
    assert set(easy) == {2, 4, 5}
    assert "over 60 min" in easy[4]["flags"]
    assert "quicker than easy" in easy[5]["flags"]
    assert res.km == pytest.approx(sum(a["distance"] for a in acts) / 1000)


def test_missed_and_pending():
    wk = PLAN.week_for(date(2026, 3, 25))
    res = match_week(wk, [], PLAN, today=date(2026, 3, 25))
    assert all(r.status == "pending" for _, r in res.slots)
    res = match_week(wk, [], PLAN, today=date(2026, 4, 1))
    assert all(r.status == "missed" for _, r in res.slots)


def test_long_run_slot_and_race():
    wk = PLAN.week_for(date(2026, 4, 7))  # week 13: long run, Tue T, Sat 10K
    acts = [
        act(10, "2026-04-06", [lap(18, 365)]),  # ~110 min
        act(11, "2026-04-07", [lap(3, 360)] + [x for _ in range(4) for x in (lap(1, 270), jog(60))] + [lap(3, 360)]),
        act(12, "2026-04-11", [lap(2, 400), ]),  # warm-up jog
        act(13, "2026-04-11", [lap(10, 262)], wt=1),  # 43:40 race
    ]
    res = match_week(wk, acts, PLAN, today=date(2026, 4, 12))
    got = {slot["id"]: r for slot, r in res.slots}
    assert got["Q1"].activity_id == 10 and got["Q1"].status == "done"
    assert got["Q2"].activity_id == 11 and got["Q2"].status == "done"
    assert got["RACE"].activity_id == 13 and "43:40" in got["RACE"].summary and "VDOT 46.9" in got["RACE"].summary
    assert [e["id"] for e in res.easy] == [12]


def test_vdot_agrees_across_distances():
    # equivalent performances at three distances should give the same number
    assert vdot(10000, 50 * 60 + 3) == pytest.approx(40.0, abs=0.2)
    assert vdot(5000, 24 * 60 + 8) == pytest.approx(40.0, abs=0.2)
    assert vdot(42195, 3 * 3600 + 49 * 60 + 45) == pytest.approx(40.0, abs=0.3)


# ---------------------------------------------------------------- no laps: rolling-average detection

class Stream:
    """Build a watch-like time/distance stream. Smart recording: samples every 1-6 s."""
    GAPS = [1, 3, 5, 2, 6, 4, 1, 5]

    def __init__(self):
        self.t, self.d, self.k = [0.0], [0.0], 0

    def run(self, seconds, pace, wobble=0.0, wobble_period=30):
        end = self.t[-1] + seconds
        while self.t[-1] < end:
            dt = min(self.GAPS[self.k % len(self.GAPS)], end - self.t[-1])
            self.k += 1
            # pace swings +-wobble s/km every wobble_period s (hills, GPS)
            p = pace + (wobble if int(self.t[-1] // wobble_period) % 2 else -wobble)
            self.t.append(self.t[-1] + dt)
            self.d.append(self.d[-1] + dt * 1000 / p)
        return self

    def pause(self, seconds):
        self.t.append(self.t[-1] + seconds)
        self.d.append(self.d[-1])
        return self

    def pieces(self):
        p, src = build_pieces({"laps": []}, {"time": {"data": self.t}, "distance": {"data": self.d}})
        assert src == "streams"
        return p


def test_reps_with_jog_recoveries_and_no_laps():
    # week 10 Q2: 5 x 1.5 km @ 4:22, recoveries are 2:30 jogs at 6:00 (not walks)
    s = Stream().run(18 * 60, 360)
    for _ in range(5):
        s.run(1.5 * 262, 262, wobble=6).run(150, 360)
    s.run(18 * 60, 360)
    slot = PLAN.week_for(date(2026, 4, 29)).slots[1]
    r = grade_quality(slot, s.pieces(), date(2026, 4, 29), PLAN)
    assert r.status == "done", r.summary
    assert r.zones[0].reps == 5
    assert r.zones[0].km == pytest.approx(7.5, abs=0.3)


def test_noisy_marathon_pace_stays_one_block():
    # week 15 Q1: 2E + 10 M + 2E + 4 M + 2E, with M swinging +-25 s/km every 30 s
    s = Stream().run(2 * 360, 360).run(10 * 315, 315, wobble=25).run(2 * 360, 360)
    s.run(4 * 315, 315, wobble=25).run(2 * 360, 360)
    slot = PLAN.week_for(date(2026, 3, 23)).slots[0]
    r = grade_quality(slot, s.pieces(), date(2026, 3, 23), PLAN)
    assert r.zones[0].reps == 2, r.summary
    assert r.status == "done", r.summary


def test_pauses_are_left_out():
    s = Stream().run(600, 300).pause(300).run(600, 300)
    assert sum(sec for sec, _ in s.pieces()) == pytest.approx(1200, abs=10)


def test_pieces_from_streams_keeps_distance():
    s = Stream().run(1234, 300)
    assert sum(m for _, m in pieces_from_streams(s.t, s.d)) == pytest.approx(s.d[-1], abs=1)


# ---------------------------------------------------------------- progress

def test_week_left_and_plan_progress():
    weeks = [PLAN.week_for(date(2026, 3, 19)), PLAN.week_for(date(2026, 3, 25))]
    today = date(2026, 3, 25)
    acts = [act(1, "2026-03-19", [lap(3, 360)] + [x for _ in range(5) for x in (lap(1, 270), jog(60))] + [lap(3, 360)]),
            act(2, "2026-03-23", [lap(10, 360)])]
    res = [match_week(w, acts, PLAN, today) for w in weeks]
    left = week_left(res[1])
    assert [s["id"] for s in left["slots"]] == ["Q1", "Q2"]
    assert left["km"] == pytest.approx(50 - 10)
    assert left["easy"] == 4
    p = plan_progress(res, date(2026, 7, 5), today)
    assert p["q"]["done"] == 1 and p["q"]["pending"] == 2
    assert p["km_target"] == 40 + 50
    assert p["days_to_race"] == 102


# ---------------------------------------------------------------- blocks, manual assignment, splits

from app.modules.running.analysis import km_splits  # noqa: E402
from app.modules.running.blocks import apply_blocks, format_blocks, from_form, parse_text  # noqa: E402


def test_plan_text_reads_as_blocks():
    note, b = parse_text("Thursday: 3E + 4 × 1.6 km T, 1 min rest + 3E")
    assert note == "Thursday"
    assert [(x["reps"], x["amount"], x["unit"], x["zone"]) for x in b] == [(1, 3, "km", "E"), (4, 1.6, "km", "T"), (1, 3, "km", "E")]
    assert b[1]["rest"] == "1 min rest"
    assert format_blocks(b) == "3E + 4 × 1.6 km T, 1 min rest + 3E"
    _, b = parse_text("3E + 4 × 2 km @ 10k pace, 2:30 jog + 3E")
    assert b[1]["zone"] == "TENK"


def test_every_plan_slot_has_blocks():
    for w in PLAN.weeks:
        for s in w.slots:
            if s["type"] != "race":
                assert s["blocks"], (w.n, s["id"])


def test_edited_blocks_drive_grading():
    slot = apply_blocks({"id": "Q2", "label": "Q2"}, from_form(["1", "2", "1"], ["3", "2", "3"], ["km"] * 3,
                                                               ["E", "TENK", "E"], ["", "2:30 jog", ""]))
    assert slot["type"] == "quality" and slot["parts"] == [{"zone": "TENK", "reps": 2, "km": 2.0}]
    assert slot["text"] == "3E + 2 × 2 km 10k, 2:30 jog + 3E"
    long = apply_blocks({"id": "Q1"}, from_form(["1"], ["110"], ["min"], ["E"], [""]))
    assert long["type"] == "long" and long["min_minutes"] == 110


@pytest.mark.parametrize("form", [
    (["0"], ["3"], ["km"], ["E"], [""]),       # count too low
    (["1"], ["-2"], ["km"], ["E"], [""]),      # negative amount
    (["1"], ["3"], ["miles"], ["E"], [""]),    # unknown unit
    (["1"], ["3"], ["km"], ["Z"], [""]),       # unknown zone
    (["x"], ["3"], ["km"], ["E"], [""]),       # not a number
    ([""], [""], ["km"], ["E"], [""]),         # nothing
])
def test_block_form_rejects_bad_input(form):
    with pytest.raises(ValueError):
        from_form(*form)


def test_run_set_by_hand_beats_automatic_matching():
    wk = PLAN.week_for(date(2026, 3, 25))
    q1 = act(1, "2026-03-23", [lap(2, 360), lap(10, 315), lap(2, 360), lap(4, 315), lap(2, 360)])
    other = act(2, "2026-03-28", [lap(12, 330)])
    auto = match_week(wk, [q1, other], PLAN, date(2026, 3, 30))
    assert {s["id"]: r.activity_id for s, r in auto.slots}["Q1"] == 1
    hand = match_week(wk, [q1, other], PLAN, date(2026, 3, 30), assign={2: "Q1", 1: "easy"})
    got = {s["id"]: r for s, r in hand.slots}
    assert got["Q1"].activity_id == 2 and got["Q1"].manual
    assert [e["id"] for e in hand.easy] == [1]


def test_km_splits():
    pieces = [(5.0, 1000 / 300 * 5)] * 120 + [(5.0, 1000 / 260 * 5)] * 260  # 2 km at 5:00, then 5 km at 4:20
    sp = km_splits(pieces, on=date(2026, 3, 25), plan=PLAN)
    assert len(sp) == 7
    assert [round(s["pace"]) for s in sp] == [300, 300, 260, 260, 260, 260, 260]
    assert sp[0]["zone"] == "M" and sp[3]["zone"] == "TENK"
    assert sum(s["metres"] for s in sp) == pytest.approx(sum(m for _, m in pieces))


from app.modules.running.analysis import series_from_streams  # noqa: E402


def test_heart_rate_lines_up_with_pieces_and_splits():
    s = Stream().run(600, 300).pause(120).run(600, 240)
    hr = [140.0 if t <= 600 else 170.0 for t in s.t]
    hr[3] = None  # a dropout in the strap
    pieces = s.pieces()
    series = series_from_streams(s.t, hr)
    assert len(series) == len(pieces)
    sp = km_splits(pieces, hr=series)
    assert sp[0]["hr"] == 140 and sp[-1]["hr"] == 170


def test_old_database_gets_hr_column(tmp_path, monkeypatch):
    import sqlite3
    from app.core import config, db
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE run_activities (id INTEGER PRIMARY KEY, start_date_local TEXT NOT NULL, name TEXT, "
                "sport_type TEXT, workout_type INTEGER, distance REAL, moving_time INTEGER, elapsed_time INTEGER, "
                "average_heartrate REAL, pieces TEXT NOT NULL, pieces_source TEXT, raw TEXT, fetched_at INTEGER NOT NULL)")
    con.commit(); con.close()
    monkeypatch.setattr(config, "DB_PATH", path)
    db.upsert_run({"id": 1, "start_date_local": "2026-03-23T07:00:00", "distance": 1000, "moving_time": 300,
                   "pieces": "[[300, 1000]]", "hr": "[150]", "fetched_at": 0})
    assert db.get_run(1)["hr"] == [150]


# ---- progress page ----
from app.modules.running import progress as P


def _steady(minutes, pace_s, bpm):
    """5 s pieces at one pace and heart rate."""
    n = int(minutes * 12)
    return [(5.0, 5000 / pace_s)] * n, [bpm] * n


def test_easy_efficiency_rewards_lower_hr_at_same_pace():
    p, h = _steady(40, 330, 150)
    fit = P.easy_efficiency(p, h)
    p2, h2 = _steady(40, 330, 140)
    fitter = P.easy_efficiency(p2, h2)
    assert fit and fitter and fitter["eff"] > fit["eff"]
    assert abs(P.pace_at(fit["eff"], 150) - 330) < 2  # 5:30 at 150 bpm reads as 5:30
    assert P.easy_efficiency(*_steady(15, 330, 150)) is None  # too short after warm-up
    assert P.easy_efficiency(*_steady(40, 250, 170)) is None  # not easy running
    assert P.easy_efficiency(p, None) is None


def test_best_effort_finds_fastest_stretch():
    slow, _ = _steady(10, 360, 140)   # 10 min at 6:00
    fast, _ = _steady(10, 240, 170)   # 10 min at 4:00 = 2.5 km
    t = P.best_effort(slow + fast + slow, 2000)
    assert abs(t - 480) < 1           # 2 km at 4:00/km
    assert P.best_effort(slow, 5000) is None


def test_riegel_and_time_format():
    assert P.fmt_time(P.riegel(20 * 60, 5000)) == "3:11:49"  # 20:00 5k -> about 3:12
    assert P.fmt_time(65) == "1:05" and P.fmt_time(None) == "–"


def test_saving_an_unchanged_session_is_not_an_edit():
    from app.modules.running.plan import Plan
    plan = Plan.load()
    q2 = next(w for w in plan.weeks if w.n == 15).slot("Q2")
    same = Plan.load().apply_edits({"15:Q2": q2["blocks"]})
    changed = Plan.load().apply_edits({"15:Q2": [{"reps": 3, "amount": 3, "unit": "km", "zone": "T", "rest": ""}]})
    assert not next(w for w in same.weeks if w.n == 15).slot("Q2").get("edited")
    assert next(w for w in changed.weeks if w.n == 15).slot("Q2").get("edited")


# ---- matched runs ----
def test_group_routes_by_ends_and_distance():
    from app.modules.running.garmin import group_routes
    base = {"startLatitude": 10.0, "startLongitude": 20.0, "endLatitude": 10.0, "endLongitude": 20.0}
    acts = [
        {"activityId": 1, "startTimeLocal": "2025-12-30", "distance": 10000, **base},
        {"activityId": 2, "startTimeLocal": "2026-01-06", "distance": 10500, **base, "endLatitude": 10.001},  # ~110 m off
        {"activityId": 3, "startTimeLocal": "2026-01-07", "distance": 13000, **base},                        # too long
        {"activityId": 4, "startTimeLocal": "2026-01-08", "distance": 10000, **base, "startLatitude": 10.01},  # 1.1 km off
        {"activityId": 5, "startTimeLocal": "2026-01-09", "distance": 10000},                                # treadmill
    ]
    g = group_routes(acts)
    assert g[1] == g[2] == 1 and g[3] == 3 and g[4] == 4 and g[5] is None


def test_matched_compares_same_route_at_same_heart_rate():
    from app.modules.running import progress as P
    def run(i, day, pace, bpm, route=7):
        p, h = _steady(50, pace, bpm)
        return {"id": i, "start_date_local": f"{day}T07:00:00", "distance": sum(m for _, m in p),
                "moving_time": sum(s for s, _ in p), "pieces": p, "hr": h, "route": route}
    runs = [run(1, "2025-12-30", 340, 150), run(2, "2026-01-13", 335, 150), run(3, "2026-01-29", 330, 145),
            run(9, "2026-01-30", 330, 150, route=None)]
    m = P.matched(3, runs, {})
    assert m["mode"] == "route" and m["count"] == 3 and m["rows"][0]["me"]
    assert m["verdict"]["metric"] == "p150" and m["verdict"]["diff"] > 10  # faster pace and lower HR
    lone = P.matched(9, runs, {})
    assert lone["mode"] == "similar"  # never repeated: falls back to easy runs of a similar distance


# ---- easier / swap / harder ----
def test_suggest_keeps_purpose_and_follows_the_rules():
    from app.modules.running.plan import Plan
    from app.modules.running.suggest import suggest
    plan = Plan.load()
    wk = next(w for w in plan.weeks if w.n == 14)
    r = suggest(wk.slot("Q2"), wk.km, wk.start, plan)   # 30 min E + 6 x 3 min I, 2 min jog + 2E
    assert r["zone"] == "I" and round(r["planned_min"]) == 18
    easier, swap, harder = r["options"]
    assert easier["minutes"] < 18 < harder["minutes"] and abs(swap["minutes"] - 18) <= 2
    assert swap["blocks"][0] == {"reps": 1, "amount": 30.0, "unit": "min", "zone": "E", "rest": ""}  # warm-up kept
    main = [b for b in swap["blocks"] if b["zone"] == "I"][0]
    assert (main["amount"], main["unit"]) != (3, "min")                 # actually different reps
    for o in r["options"]:                                              # I jog never longer than the rep
        b = [b for b in o["blocks"] if b["zone"] == "I"][0]
        rep_s = b["amount"] * 60 if b["unit"] == "min" else b["amount"] * plan.target_pace("I", wk.start)[0]
        jog = b["rest"].split()[0]
        jog_s = int(jog.split(":")[0]) * 60 + (int(jog.split(":")[1]) if ":" in jog else 0)
        assert jog_s <= rep_s
    long_run = next(w for w in plan.weeks if w.n == 13).slot("Q1")      # 90-110 min easy
    assert suggest(long_run, 60, wk.start, plan) is None


def test_threshold_suggestions_use_distance():
    from app.modules.running.plan import Plan
    from app.modules.running.suggest import suggest
    plan = Plan.load()
    for w in plan.weeks:
        for s in w.slots:
            r = suggest(s, w.km, w.start, plan)
            if r and r["zone"] == "T":
                for o in r["options"]:
                    assert all(b["unit"] == "km" for b in o["blocks"] if b["zone"] == "T"), o["text"]


# ---- the example plan that ships with the app ----
def test_example_plan_is_readable_and_consistent():
    from pathlib import Path
    plan = Plan.load(Path(__file__).resolve().parents[1] / "data" / "plan.json")
    assert [w.n for w in plan.weeks] == list(range(12, 0, -1))
    assert plan.is_race_week(plan.weeks[-1]) and plan.race_date == plan.weeks[-1].end
    for w in plan.weeks:
        for s in w.slots:
            assert s["type"] == "race" or s["blocks"], (w.n, s["id"])


def test_plan_path_setting_is_used(tmp_path, monkeypatch):
    import json
    from app.core import config
    mine = tmp_path / "mine.json"
    mine.write_text(json.dumps(PLAN.raw | {"name": "My plan"}))
    monkeypatch.setattr(config, "PLAN_PATH", mine)
    assert Plan.load().name == "My plan"
