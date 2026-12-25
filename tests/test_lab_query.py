"""LabQuery: the JSON a language model sends to set up the Lab."""
from datetime import date

import pytest

from app.modules.lab import query


def q(**kw):
    base = {"note": "", "status": "ok", "level": "runs", "x": "sleep_vs", "y": "p150_trend", "runs": "easy",
            "lag": 0, "view": "scatter", "hold": None, "color": "none", "outliers": "drop", "from": None, "to": None}
    return base | kw


@pytest.mark.parametrize("question,answer", query.EXAMPLES)
def test_every_prompt_example_is_valid(question, answer):
    assert set(answer) == set(query.schema()["required"])
    query.to_state(answer)


def test_builtin_question_maps_to_page_state():
    res = query.to_state(query.EXAMPLES[0][1])
    assert res["state"] == {"level": "runs", "x": "sleep_vs", "y": "p150_trend", "kind": "E", "lag": 0,
                            "view": "curve", "h": "none", "hlo": None, "hhi": None, "c": "none", "trim": True,
                            "from": None, "to": None}


def test_pace_hold_accepts_mss_and_fixes_order():
    res = query.to_state(q(level="minutes", x="cad", y="hr", hold={"metric": "pace", "min": "5:45", "max": "5:15/km"}))
    assert (res["state"]["hlo"], res["state"]["hhi"]) == (315, 345)
    assert res["fixes"]


@pytest.mark.parametrize("bad", [
    q(level="weeks"),
    q(level="minutes", x="sleep_vs"),             # body metric isn't on the minutes table
    q(level="days", y="p150"),                    # run metric isn't on the days table
    q(x="pace", y="pace"),
    q(hold={"metric": "nope", "min": 1, "max": 2}),
    q(hold={"metric": "pace", "min": "fast", "max": 300}),
    q(**{"from": "last week"}),
    q(lag="1"),
    q(status="maybe"),
])
def test_rejects_wrong_queries(bad):
    with pytest.raises(query.QueryError):
        query.to_state(bad)


def test_small_slips_are_fixed():
    res = query.to_state(q(level="days", x="fatigue", y="hrv_vs", runs="easy", lag=9, color="run_type"))
    s = res["state"]
    assert (s["kind"], s["lag"], s["c"]) == ("all", 3, "none")
    assert len(res["fixes"]) == 3


def test_cannot_answer_needs_no_fields():
    assert query.to_state({"status": "cannot_answer", "note": "no caffeine data"})["status"] == "cannot_answer"


def test_parse_strips_fences_and_rejects_prose():
    assert query.parse('```json\n{"status": "ok"}\n```') == {"status": "ok"}
    with pytest.raises(query.QueryError):
        query.parse("Sure! Here is the chart")


def test_prompt_contains_every_metric_and_date():
    p = query.system_prompt(date(2026, 11, 28))
    assert "2026-11-28" in p
    for k in query.ALL_KEYS:
        assert f"  {k}: " in p


def test_lag_means_later_on_every_level():
    # runs: +1 = body data from the night after the run; the page counts "days before", so it flips
    assert query.to_state(q(x="hour", y="sleep_min", lag=1))["state"]["lag"] == -1
    assert query.to_state(q(level="days", x="fatigue", y="hrv_vs", runs="all", lag=1))["state"]["lag"] == 1
