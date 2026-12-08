"""Pure pairing rules: capacity, four-hour stay, deadline and single choice."""

import pytest

from domain.round_trip_planner import choose_plan

DURATIONS = {("SOUTH", "STONE_I"): 50, ("STONE_I", "SOUTH"): 50}


def sailing(code, origin, destination, minute, passengers, cycles, state="scheduled"):
    return {
        "code": code, "departure_dock": origin, "arrival_dock": destination,
        "departure_minute": minute, "passenger_space": passengers,
        "cycle_space": cycles, "state": state,
    }


def intent(**overrides):
    base = {
        "passengers": 3, "bicycles": 2, "minimum_stay_minutes": 240,
        "return_latest_minute": 18 * 60,
    }
    return {**base, **overrides}


def outbound_set():
    return [
        sailing("SW-I-070", "SOUTH", "STONE_I", 420, 20, 6),   # 到 470
        sailing("SW-I-090", "SOUTH", "STONE_I", 540, 18, 5),   # 到 590
    ]


def return_set():
    return [
        sailing("I-SW-105", "STONE_I", "SOUTH", 630, 16, 4),   # 太早：070 停留 160
        sailing("I-SW-125", "STONE_I", "SOUTH", 750, 14, 3),
        sailing("I-SW-150", "STONE_I", "SOUTH", 900, 12, 2),
        sailing("I-SW-170", "STONE_I", "SOUTH", 1020, 10, 4),
    ]


def test_picks_longest_stay_single_plan_with_full_details():
    plan = choose_plan(outbound_set(), return_set(), DURATIONS, intent())
    assert plan is not None
    # 070 靠岸 470；170 发 1020 -> 停留 550 分钟，为最大且不晚于 18:00。
    assert plan["outbound_sailing"] == "SW-I-070"
    assert plan["return_sailing"] == "I-SW-170"
    assert plan["outbound_arrival_minute"] == 470
    assert plan["stay_minutes"] == 550
    assert plan["return_latest_minute"] == 1080
    assert plan["capacity_observed"]["return"]["cycle_space"] == 4


def test_enforces_four_hour_minimum_stay():
    rows = return_set()
    # 只保留 105（070 到岸 470，105 发 630，停留 160 < 240）。
    plan = choose_plan(outbound_set(), rows[:1], DURATIONS, intent())
    assert plan is None


def test_enforces_six_pm_return_deadline():
    late = [sailing("I-SW-190", "STONE_I", "SOUTH", 1140, 12, 4)]
    plan = choose_plan(outbound_set(), late, DURATIONS, intent())
    assert plan is None


def test_requires_three_passenger_seats_on_both_legs():
    outbound = outbound_set()
    returning = return_set()
    returning[-1]["passenger_space"] = 2  # 170 只剩 2 个客位
    plan = choose_plan(outbound, returning, DURATIONS, intent())
    # 下一档 150 仍满足 3 客 2 车。
    assert plan["return_sailing"] == "I-SW-150"

    returning[2]["passenger_space"] = 0
    returning[1]["passenger_space"] = 0
    returning[0]["passenger_space"] = 0
    assert choose_plan(outbound, returning, DURATIONS, intent()) is None


def test_requires_two_cycle_slots_on_both_legs():
    returning = return_set()
    for row in returning:
        row["cycle_space"] = 1
    assert choose_plan(outbound_set(), returning, DURATIONS, intent()) is None
    # 不带单车时不再要求单车位。
    plan = choose_plan(outbound_set(), returning, DURATIONS, intent(bicycles=0))
    assert plan is not None


def test_cancelled_sailings_are_ignored():
    outbound = outbound_set()
    outbound[0]["state"] = "cancelled"
    plan = choose_plan(outbound, return_set(), DURATIONS, intent())
    assert plan["outbound_sailing"] == "SW-I-090"


def test_deterministic_tie_break_earlier_outbound_wins():
    # 两档去程配同一回程停留相同时，先发船的去程让岛上时间更长。
    outbound = [
        sailing("A", "SOUTH", "STONE_I", 400, 10, 5),
        sailing("B", "SOUTH", "STONE_I", 420, 10, 5),
    ]
    returning = [sailing("R", "STONE_I", "SOUTH", 700, 10, 5)]
    plan = choose_plan(outbound, returning, DURATIONS, intent())
    assert plan["outbound_sailing"] == "A"


def test_missing_duration_skips_route():
    plan = choose_plan(outbound_set(), return_set(), {}, intent())
    assert plan is None
