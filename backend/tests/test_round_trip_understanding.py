"""Round-trip spoken-request parsing: counts, deadline, day and dock slots."""

from datetime import date

from domain.round_trip_understanding import (
    _return_deadline,
    chinese_number,
    finalize_round_trip,
    interpret_round_trip,
)

DICTIONARY = {
    "南岸": ("SOUTH",),
    "石港岛": ("STONE_I",),
    "石港": ("STONE_E", "STONE_I"),
}
BASE_DAY = date(2026, 12, 3)


def test_chinese_numbers_include_liang():
    assert chinese_number("两") == 2
    assert chinese_number("三") == 3
    assert chinese_number("十") == 10
    assert chinese_number("12") == 12


def test_full_scenario_slots():
    intent = interpret_round_trip(
        "明早从南岸去石港岛，当天来回，三个人带两辆单车，傍晚六点前回南岸",
        BASE_DAY, DICTIONARY,
    )
    assert intent["day"] == "2026-12-04"
    assert intent["trip_kind"] == "round_trip"
    assert intent["passengers"] == 3
    assert intent["bicycles"] == 2
    assert intent["return_latest_minute"] == 18 * 60
    assert intent["minimum_stay_minutes"] == 240
    assert intent["docks"]["departure"]["selected"] == "SOUTH"
    assert intent["docks"]["arrival"]["selected"] == "STONE_I"
    assert intent["input_issues"] == []


def test_evening_without_clock_caps_at_eighteen():
    deadline, issue = _return_deadline("当天来回傍晚回南岸")
    assert deadline == 18 * 60
    assert issue is None


def test_return_clock_is_deadline_not_outbound_window():
    intent = interpret_round_trip(
        "明天从南岸去石港岛来回，3人2辆单车，傍晚六点前回南岸", BASE_DAY, DICTIONARY,
    )
    assert intent["return_latest_minute"] == 18 * 60
    # 去程没有额外钟点限制时保持全天窗口。
    assert intent["input_issues"] == []


def test_defaults_when_counts_omitted():
    intent = interpret_round_trip(
        "明天从南岸去石港岛当天来回", BASE_DAY, DICTIONARY,
    )
    assert intent["passengers"] == 1
    assert intent["bicycles"] == 0
    assert intent["return_latest_minute"] == 1440


def test_missing_round_trip_marker_is_an_issue():
    intent = interpret_round_trip(
        "明早从南岸去石港岛，三个人", BASE_DAY, DICTIONARY,
    )
    assert any("往返" in problem for problem in intent["input_issues"])


def test_conflicting_day_words():
    intent = interpret_round_trip(
        "今天明天从南岸去石港岛当天来回", BASE_DAY, DICTIONARY,
    )
    assert any("日期" in problem for problem in intent["input_issues"])


def test_ambiguous_dock_kept_as_candidates_for_clarify():
    intent = interpret_round_trip(
        "明早从南岸去石港，当天来回，两个人", BASE_DAY,
        {"南岸": ("SOUTH",), "石港": ("STONE_E", "STONE_I")},
    )
    slot = intent["docks"]["arrival"]
    assert slot["selected"] is None
    assert set(slot["candidates"]) == {"STONE_E", "STONE_I"}
    finalized = finalize_round_trip(intent, None, None)
    assert any("到达码头" in issue for issue in finalized["clarifications"])


def test_finalize_with_choice_and_same_dock_guard():
    intent = interpret_round_trip(
        "明早从南岸去石港岛当天来回", BASE_DAY, DICTIONARY,
    )
    finalized = finalize_round_trip(intent, "SOUTH", "STONE_I")
    assert finalized["clarifications"] == []
    bad = finalize_round_trip(intent, "SOUTH", "SOUTH")
    assert any("相同" in issue for issue in bad["clarifications"])
