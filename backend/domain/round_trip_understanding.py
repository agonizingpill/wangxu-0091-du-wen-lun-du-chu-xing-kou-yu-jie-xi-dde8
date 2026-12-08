"""Parse spoken same-day round-trip requests into concrete planning slots.

The single-leg pipeline in ``understanding`` keeps ambiguity as dock
candidates; this module reuses that dictionary layer and adds the
round-trip specific slots: party size, bicycle count, the latest allowed
return departure and the minimum on-island stay.
"""

import re

from domain.alias_catalog import identify_docks
from domain.periods import clock_hour
from domain.text_normalization import normalize
from domain.understanding import _DEPARTURE_MARKS, _DIRECTION_PREFIX

_DAY_WORDS = {"今天": 0, "今晚": 0, "今早": 0, "明天": 1, "明早": 1, "明晚": 1, "后天": 2}
# 与 periods._CLOCK 同构，但单独捕获，避免去程时段与回程截止互相干扰。
_CLOCK = re.compile(
    r"(?<![0-9])(?P<hour>[0-9]{1,2}|[零一二两三四五六七八九十]{1,3})"
    r"(?:[:点时](?P<minute>[0-9]{1,2}分?|半)?)(?P<qualifier>之前|以前|之后|以后|前|后)?"
)
_RETURN_MARK = re.compile(r"回程|返程|返回|回去|当天来回|当日往返|当天往返|往返|回")
_EVENING_DEADLINE = re.compile(r"傍晚|黄昏")
_PASSENGER = re.compile(r"(?P<num>[0-9]+|[零一二两三四五六七八九十]{1,3})个?(?:人|位|名)(?![单车])")
_BICYCLE = re.compile(r"(?P<num>[0-9]+|[零一二两三四五六七八九十]{1,3})辆?(?:单车|自行车)")
_ROUND_TRIP = re.compile(r"来回|往返|回程|返程|返回|回去|回南岸|回[^\s，。、]{0,4}")
_STAY_MINUTES = 4 * 60
_RETURN_LATEST_DEFAULT = 1440
_EVENING_LATEST = 18 * 60
_CAPACITY_LIMIT = 32767


def chinese_number(token: str) -> int:
    if token.isascii():
        return int(token)
    digits = dict(zip("零一二三四五六七八九", range(10))) | {"两": 2}
    left, ten, right = token.partition("十")
    if not ten:
        return digits[token]
    tens = digits.get(left, 0) if left else 1
    units = digits.get(right, 0) if right else 0
    return 10 * tens + units


def _count(pattern: re.Pattern, text: str, default: int) -> tuple[int, str | None]:
    matches = list(pattern.finditer(text))
    if not matches:
        return default, None
    values = {chinese_number(match["num"]) for match in matches}
    if len(values) > 1:
        return default, "同一查询里的数量描述互相冲突"
    value = values.pop()
    if not 1 <= value <= _CAPACITY_LIMIT:
        return default, "出行数量超出可受理范围"
    return value, None


def _return_deadline(text: str) -> tuple[int, str | None]:
    """Latest minute-of-day at which the return leg may depart."""
    evening = bool(_EVENING_DEADLINE.search(text))
    deadline, issue = _RETURN_LATEST_DEFAULT, None
    if evening:
        deadline = min(deadline, _EVENING_LATEST)
    tail_marks = list(_RETURN_MARK.finditer(text))
    clocks = list(_CLOCK.finditer(text))
    if tail_marks and clocks:
        # 只把紧邻回程标记的钟点当作回程截止；去程钟点（如“明早”）不在此列。
        nearby = [
            clock for clock in clocks
            if min(abs(clock.start() - mark.start()) for mark in tail_marks) <= 12
        ]
        if nearby:
            clock = min(
                nearby,
                key=lambda item: min(abs(item.start() - mark.start()) for mark in tail_marks),
            )
            hour = clock_hour(clock["hour"])
            given = clock["minute"]
            minute = 30 if given == "半" else int((given or "0").rstrip("分"))
            if not (0 <= hour <= 23 and minute <= 59):
                return deadline, "回程钟点超出 00:00–23:59"
            # “傍晚六点”这类口语钟点按傍晚语境折算成 12 小时制的下午时刻。
            if evening and 0 < hour < 12:
                hour += 12
            point = hour * 60 + minute
            qualifier = clock["qualifier"] or ""
            if qualifier.endswith("后"):
                issue = "回程需要的是最晚钟点，'之后'无法作为截止条件"
            else:
                deadline = min(deadline, point)
    return deadline, issue


def _round_trip_dock_slots(text: str, dictionary: dict[str, tuple[str, ...]]) -> dict[str, list[str]]:
    """Slot docks for round trips; the "回 X" mention names the home (departure) dock.

    Reusing the one-way slot logic would misread "傍晚六点前回南岸" as an
    arrival candidate, so "回" is treated as a homeward marker here.
    """
    slots = {"departure": set(), "arrival": set()}
    unmarked = []
    last = 0
    for mention in identify_docks(text, dictionary):
        prefix = text[last:mention.start]
        marker = _DIRECTION_PREFIX.search(prefix)
        if marker is not None:
            slot = "departure" if marker[0] in _DEPARTURE_MARKS else "arrival"
            slots[slot].update(mention.codes)
        elif prefix.rstrip("，。、,. ").endswith("回"):
            slots["departure"].update(mention.codes)
        else:
            unmarked.append(mention.codes)
        last = mention.end
    missing = [slot for slot, codes in slots.items() if not codes]
    roles = missing + ["arrival"] * max(0, len(unmarked) - len(missing))
    for role, codes in zip(roles, unmarked):
        slots[role].update(codes)
    return {slot: sorted(codes) for slot, codes in slots.items()}


def interpret_round_trip(utterance: str, service_day, dictionary: dict) -> dict:
    text = normalize(utterance)
    problems: list[str] = []

    offsets = {_DAY_WORDS[word] for word in _DAY_WORDS if word in text}
    if len(offsets) > 1:
        problems.append("同一查询包含互相冲突的出行日期")
        day = service_day
    else:
        from datetime import timedelta

        day = service_day + timedelta(days=next(iter(offsets), 0))

    if not _ROUND_TRIP.search(text):
        problems.append("未识别到往返或回程描述，请按当天往返重新表达")

    passengers, passenger_issue = _count(_PASSENGER, text, 1)
    if passenger_issue:
        problems.append(passenger_issue)
    bicycles, bicycle_issue = _count(_BICYCLE, text, 0)
    if bicycle_issue:
        problems.append(bicycle_issue)

    return_deadline, deadline_issue = _return_deadline(text)
    if deadline_issue:
        problems.append(deadline_issue)

    candidates = _round_trip_dock_slots(text, dictionary)
    return {
        "day": day.isoformat(),
        "trip_kind": "round_trip",
        "passengers": passengers,
        "bicycles": bicycles,
        "return_latest_minute": return_deadline,
        "minimum_stay_minutes": _STAY_MINUTES,
        "input_issues": problems,
        "docks": {
            role: {"candidates": codes, "selected": codes[0] if len(codes) == 1 else None}
            for role, codes in candidates.items()
        },
    }


def finalize_round_trip(interpretation: dict, departure: str | None, arrival: str | None) -> dict:
    issues = interpretation["input_issues"].copy()
    for role, chosen in (("departure", departure), ("arrival", arrival)):
        slot = interpretation["docks"][role]
        if chosen:
            slot["selected"] = chosen
        if slot["selected"] is None:
            direction = "出发" if role == "departure" else "到达"
            request = "存在多个候选，请选择" if slot["candidates"] else "未识别，请补充"
            issues.append(f"{direction}码头{request}")
    origin = interpretation["docks"]["departure"]["selected"]
    destination = interpretation["docks"]["arrival"]["selected"]
    if origin and origin == destination:
        issues.append("出发与到达码头相同，请重新提交路线")
    return {**interpretation, "clarifications": issues}
