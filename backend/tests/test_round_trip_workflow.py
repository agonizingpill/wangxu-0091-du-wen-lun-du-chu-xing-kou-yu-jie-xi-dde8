"""Repository workflow on an in-memory connection: void, replan, stale feeds.

A real PostgreSQL server is not available in this environment, so the
persistence functions are exercised against a small in-memory connection
that understands the exact SQL statements the round-trip module issues.
The pure planner rules live in ``test_round_trip_planner``.
"""

import re
from datetime import date

import pytest

from core.errors import DomainError
from domain import round_trips
from domain.round_trip_understanding import finalize_round_trip, interpret_round_trip

DICTIONARY = {"南岸": ("SOUTH",), "石港岛": ("STONE_I",)}
DAY = date(2026, 12, 4)
UTTERANCE = "明早从南岸去石港岛，当天来回，三个人带两辆单车，傍晚六点前回南岸"


def s(code, origin, destination, minute, passengers, cycles, state="scheduled"):
    return {
        "code": code, "departure_dock": origin, "arrival_dock": destination,
        "sailing_day": DAY, "departure_minute": minute,
        "passenger_space": passengers, "cycle_space": cycles,
        "car_space": 0, "state": state,
        "departure_label": origin, "arrival_label": destination,
    }


class FakeResult(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


class FakeConn:
    """Pattern-based stand-in for the handful of SQL statements in use."""

    def __init__(self):
        self.sailings = {}
        self.durations = {
            ("SOUTH", "STONE_I"): 50,
            ("STONE_I", "SOUTH"): 50,
        }
        self.availability = []          # list of snapshot dicts
        self.aliases = [
            {"alias_key": "南岸", "dock_code": "SOUTH", "scope": "shared"},
            {"alias_key": "石港", "dock_code": "STONE_E", "scope": "bay"},
            {"alias_key": "石港", "dock_code": "STONE_I", "scope": "island"},
            {"alias_key": "石港岛", "dock_code": "STONE_I", "scope": "shared"},
        ]
        self.dock_labels = {"SOUTH": "南湾渡口", "STONE_I": "石港岛码头", "STONE_E": "石港东码头"}
        self.round_trips = {}
        self.versions = []
        self.jobs = []
        self._rt_id = 0
        self._version_id = 0
        self._job_id = 0
        self._avail_id = 0
        self.locks = set()

    def transaction(self):
        class Guard:
            def __enter__(inner):
                return self

            def __exit__(inner, *exc):
                return False

        return Guard()

    # -- helpers -----------------------------------------------------------
    def _latest_snapshot(self, code):
        rows = [row for row in self.availability if row["sailing_code"] == code]
        if not rows:
            return None
        return max(rows, key=lambda row: row["sequence"])

    def _space_view(self, day, origin, destination):
        rows = []
        for sailing in self.sailings.values():
            if (sailing["sailing_day"], sailing["departure_dock"],
                    sailing["arrival_dock"]) != (day, origin, destination):
                continue
            snapshot = self._latest_snapshot(sailing["code"])
            view = dict(sailing)
            if snapshot:
                view["passenger_space"] = snapshot["passenger_space"]
                view["cycle_space"] = snapshot["cycle_space"]
            rows.append(view)
        rows.sort(key=lambda row: (row["departure_minute"], row["code"]))
        return rows

    def execute(self, sql, params=None):
        params = params or ()
        text = " ".join(sql.split())

        if text.startswith("INSERT INTO jobs"):
            self._job_id += 1
            self.jobs.append({"id": self._job_id, "kind": params[0], "payload": params[1]})
            return FakeResult([{"id": self._job_id, "kind": params[0], "status": "queued"}])

        if text.startswith("SELECT pg_advisory_xact_lock"):
            self.locks.add(params[0])
            return FakeResult()

        if text.startswith("INSERT INTO ferry_round_trips("):
            self._rt_id += 1
            rid = self._rt_id
            self.round_trips[rid] = {
                "id": rid, "utterance": params[0], "service_day": params[1],
                "context_scope": params[2], "requested_by": params[3],
                "state": "queued", "interpretation": None, "created_at": "now",
            }
            return FakeResult([{"id": rid, "state": "queued"}])

        if text.startswith("SELECT id,utterance,service_day,context_scope,state,interpretation FROM ferry_round_trips WHERE id=%s"):
            row = self.round_trips.get(params[0])
            if row is None:
                return FakeResult()
            view = dict(row)
            if hasattr(view["interpretation"], "obj"):
                view["interpretation"] = view["interpretation"].obj
            return FakeResult([view])

        if text.startswith("SELECT id,state,interpretation FROM ferry_round_trips"):
            row = self.round_trips.get(params[0])
            if row is None:
                return FakeResult()
            view = dict(row)
            if hasattr(view["interpretation"], "obj"):
                view["interpretation"] = view["interpretation"].obj
            return FakeResult([view])

        if text.startswith("UPDATE ferry_round_trips SET state=%s,interpretation=%s"):
            interpretation = params[1].obj if hasattr(params[1], "obj") else params[1]
            row = self.round_trips[params[2]]
            row["state"], row["interpretation"] = params[0], interpretation
            return FakeResult()

        if text.startswith("UPDATE ferry_round_trips SET state=%s WHERE id=%s"):
            self.round_trips[params[1]]["state"] = params[0]
            return FakeResult()

        if text.startswith("SELECT max(version_no)"):
            numbers = [v["version_no"] for v in self.versions if v["round_trip_id"] == params[0]]
            return FakeResult([{"version_no": max(numbers) if numbers else None}])

        if text.startswith("INSERT INTO ferry_round_trip_versions"):
            self._version_id += 1
            plan = params[5].obj if hasattr(params[5], "obj") else params[5]
            version = {
                "id": self._version_id, "round_trip_id": params[0], "version_no": params[1],
                "state": params[2], "outbound_sailing": params[3],
                "return_sailing": params[4], "plan": plan,
                "voided_at": None, "voided_reason": None,
            }
            self.versions.append(version)
            return FakeResult([{"id": self._version_id, "version_no": params[1], "state": params[2]}])

        if text.startswith("UPDATE ferry_round_trip_versions v SET state='void'"):
            reason, outbound, returning = params
            touched = []
            for version in self.versions:
                if version["state"] != "recommended":
                    continue
                if version["outbound_sailing"] in (outbound, returning) or \
                        version["return_sailing"] in (outbound, returning):
                    version["state"] = "void"
                    version["voided_at"] = "now"
                    version["voided_reason"] = reason
                    touched.append({"round_trip_id": version["round_trip_id"]})
            return FakeResult(touched)

        if text.startswith("UPDATE ferry_round_trip_versions SET state='superseded'"):
            for version in self.versions:
                if version["id"] == params[0]:
                    version["state"] = "superseded"
            return FakeResult()

        if text.startswith("SELECT id,version_no,state FROM ferry_round_trip_versions"):
            numbers = [v for v in self.versions if v["round_trip_id"] == params[0]]
            latest = max(numbers, key=lambda v: v["version_no"]) if numbers else None
            return FakeResult([dict(latest)] if latest else [])

        if text.startswith("SELECT code,") and "ferry_sailings WHERE code=%s" in text:
            row = self.sailings.get(params[0])
            return FakeResult([dict(row)] if row else [])

        if text.startswith("SELECT max(sequence)"):
            sequences = [row["sequence"] for row in self.availability if row["sailing_code"] == params[0]]
            return FakeResult([{"sequence": max(sequences) if sequences else None}])

        if text.startswith("INSERT INTO ferry_sailing_availability"):
            self._avail_id += 1
            snapshot = {
                "id": self._avail_id, "sailing_code": params[0], "sequence": params[1],
                "passenger_space": params[2], "cycle_space": params[3],
                "recorded_by": params[4], "recorded_at": "now",
            }
            self.availability.append(snapshot)
            return FakeResult([dict(snapshot)])

        if "LEFT JOIN LATERAL" in text:
            return FakeResult(self._space_view(params[0], params[1], params[2]))

        if text.startswith("SELECT departure_dock,arrival_dock,crossing_minutes FROM ferry_route_durations"):
            return FakeResult(
                [{"departure_dock": a, "arrival_dock": b, "crossing_minutes": minutes}
                 for (a, b), minutes in self.durations.items()]
            )

        if text.startswith("SELECT 1 FROM ferry_docks"):
            return FakeResult([{"1": 1}] if params[0] in {"SOUTH", "STONE_I"} else [])

        if text.startswith("SELECT id,utterance,service_day,context_scope,state,interpretation,created_at FROM ferry_round_trips"):
            row = self.round_trips.get(params[0])
            return FakeResult([dict(row)] if row else [])

        if text.startswith("SELECT v.id,v.version_no"):
            rows = [dict(v) for v in self.versions if v["round_trip_id"] == params[0]]
            rows.sort(key=lambda v: v["version_no"])
            return FakeResult(rows)

        if text.startswith("SELECT id,utterance,state,service_day,created_at FROM ferry_round_trips"):
            rows = [
                {"id": row["id"], "utterance": row["utterance"], "state": row["state"],
                 "service_day": row["service_day"], "created_at": row["created_at"]}
                for row in self.round_trips.values()
            ]
            return FakeResult(rows)

        if text.startswith("SELECT alias_key, dock_code, scope FROM ferry_aliases"):
            scope = params[1]
            rows = [
                dict(row) for row in self.aliases
                if row["scope"] == "shared" or scope is None or row["scope"] == scope
            ]
            return FakeResult(rows)

        if text.startswith("SELECT code,label FROM ferry_docks"):
            return FakeResult(
                [{"code": code, "label": label} for code, label in self.dock_labels.items()]
            )

        raise AssertionError(f"unexpected SQL: {text}")


@pytest.fixture()
def conn():
    fake = FakeConn()
    fake.sailings = {
        row["code"]: row for row in (
            s("SW-I-070", "SOUTH", "STONE_I", 420, 20, 6),
            s("SW-I-090", "SOUTH", "STONE_I", 540, 18, 5),
            s("I-SW-105", "STONE_I", "SOUTH", 630, 16, 4),
            s("I-SW-125", "STONE_I", "SOUTH", 750, 14, 3),
            s("I-SW-150", "STONE_I", "SOUTH", 900, 12, 2),
            s("I-SW-170", "STONE_I", "SOUTH", 1020, 10, 4),
        )
    }
    return fake


def _run_initial_plan(conn):
    created = round_trips.create_round_trip(
        conn, utterance=UTTERANCE, service_day=date(2026, 12, 3),
        context_scope=None, actor=7,
    )
    result = round_trips.plan_round_trip(conn, created["id"])
    return created["id"], result


def test_full_plan_returns_single_pair_with_stay_duration(conn):
    rid, result = _run_initial_plan(conn)
    assert result["state"] == "ready"
    assert result["outbound_sailing"] == "SW-I-070"
    assert result["return_sailing"] == "I-SW-170"
    assert result["stay_minutes"] == 550
    detail = round_trips.round_trip_detail(conn, rid)
    # 原问句始终留在主记录上。
    assert detail["round_trip"]["utterance"] == UTTERANCE
    assert len(detail["versions"]) == 1
    plan = detail["versions"][0]["plan"]
    assert plan["outbound_sailing"] == "SW-I-070"
    assert plan["return_sailing"] == "I-SW-170"
    assert plan["stay_minutes"] == 550
    assert plan["outbound_arrival_minute"] == 470


def test_availability_update_voids_recommendation_but_keeps_history(conn):
    rid, _ = _run_initial_plan(conn)
    outcome = round_trips.record_availability(
        conn, sailing_code="I-SW-170", sequence=2,
        passenger_space=0, cycle_space=0, actor=9,
    )
    assert rid in outcome["voided_round_trips"]
    assert conn.round_trips[rid]["state"] == "void"
    version = conn.versions[0]
    assert version["state"] == "void"
    assert "作废" in version["voided_reason"]
    # 历史版本里的原推荐仍可读到去程、返程和停留时长。
    assert version["plan"]["return_sailing"] == "I-SW-170"


def test_stale_sequence_is_rejected_and_cannot_restore_sold_out_seats(conn):
    rid, _ = _run_initial_plan(conn)
    round_trips.record_availability(
        conn, sailing_code="I-SW-170", sequence=2,
        passenger_space=0, cycle_space=0, actor=9,
    )
    # 晚到的旧序号（2 之后又来一个 2，甚至更老的 1）必须被拒绝。
    with pytest.raises(DomainError) as exc:
        round_trips.record_availability(
            conn, sailing_code="I-SW-170", sequence=2,
            passenger_space=10, cycle_space=4, actor=9,
        )
    assert "过期" in exc.value.detail
    with pytest.raises(DomainError):
        round_trips.record_availability(
            conn, sailing_code="I-SW-170", sequence=1,
            passenger_space=10, cycle_space=4, actor=9,
        )
    # 重新推荐只能基于最新快照：170 卖完，落到 150，而不是复活 170。
    replanned = round_trips.replan(conn, rid)
    assert replanned["state"] == "ready"
    assert replanned["return_sailing"] == "I-SW-150"
    detail = round_trips.round_trip_detail(conn, rid)
    assert [v["state"] for v in detail["versions"]] == ["void", "recommended"]
    assert detail["versions"][0]["plan"]["return_sailing"] == "I-SW-170"
    assert detail["versions"][1]["plan"]["return_sailing"] == "I-SW-150"
    # 原问句依旧只有一份、未被改写。
    assert detail["round_trip"]["utterance"] == UTTERANCE


def test_replan_allowed_only_when_void(conn):
    rid, _ = _run_initial_plan(conn)
    with pytest.raises(DomainError) as exc:
        round_trips.replan(conn, rid)
    assert exc.value.status == 409


def test_replan_to_no_sailing_appends_no_sailing_version(conn):
    rid, _ = _run_initial_plan(conn)
    # 把所有回程打到不满足 3 客 2 车。
    for code in ("I-SW-105", "I-SW-125", "I-SW-150", "I-SW-170"):
        seq = 2
        round_trips.record_availability(
            conn, sailing_code=code, sequence=seq,
            passenger_space=1, cycle_space=0, actor=9,
        )
    result = round_trips.replan(conn, rid)
    assert result["state"] == "no_sailing"
    detail = round_trips.round_trip_detail(conn, rid)
    assert [v["state"] for v in detail["versions"]] == ["void", "no_sailing"]
    assert detail["round_trip"]["state"] == "no_sailing"


def test_unknown_sailing_feed_is_rejected(conn):
    with pytest.raises(DomainError) as exc:
        round_trips.record_availability(
            conn, sailing_code="NO-SUCH", sequence=1,
            passenger_space=1, cycle_space=1, actor=9,
        )
    assert exc.value.status == 404


def test_clarify_then_resolve_then_plan(conn):
    created = round_trips.create_round_trip(
        conn, utterance="明早从南岸去石港，当天来回，两个人",
        service_day=date(2026, 12, 3), context_scope=None, actor=7,
    )
    rid = created["id"]
    result = round_trips.plan_round_trip(conn, rid)
    assert result["state"] == "clarify"
    resolved = round_trips.resolve_round_trip(conn, rid, None, "STONE_I", 7)
    assert resolved["state"] == "queued"
    planned = round_trips.plan_round_trip(conn, rid)
    assert planned["state"] == "ready"
    assert conn.round_trips[rid]["utterance"].startswith("明早从南岸去石港")


def test_second_feed_voids_replan_and_third_version_keeps_full_history(conn):
    rid, _ = _run_initial_plan(conn)
    # 第一次余位更新：170 卖完 -> 作废版本 1。
    round_trips.record_availability(
        conn, sailing_code="I-SW-170", sequence=2,
        passenger_space=0, cycle_space=0, actor=9,
    )
    second = round_trips.replan(conn, rid)
    assert second["version_no"] == 2
    assert second["return_sailing"] == "I-SW-150"
    # 第二次余位更新：150 也卖完 -> 作废版本 2（序号按班次独立，2 是 150 的首条快照）。
    round_trips.record_availability(
        conn, sailing_code="I-SW-150", sequence=2,
        passenger_space=0, cycle_space=0, actor=9,
    )
    # 同一班次再推不大于当前序号的记录必须被拒绝。
    with pytest.raises(DomainError):
        round_trips.record_availability(
            conn, sailing_code="I-SW-150", sequence=2,
            passenger_space=9, cycle_space=9, actor=9,
        )
    assert conn.round_trips[rid]["state"] == "void"
    third = round_trips.replan(conn, rid)
    assert third["version_no"] == 3
    assert third["return_sailing"] == "I-SW-125"
    detail = round_trips.round_trip_detail(conn, rid)
    assert [v["state"] for v in detail["versions"]] == ["void", "void", "recommended"]
    assert [v["plan"]["return_sailing"] for v in detail["versions"]] == [
        "I-SW-170", "I-SW-150", "I-SW-125",
    ]
    assert detail["round_trip"]["utterance"] == UTTERANCE
