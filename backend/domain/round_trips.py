"""Round-trip intake, availability feeds, voiding and replan history.

History is append-only: the original utterance lives once on
``ferry_round_trips`` and every recommendation is a new
``ferry_round_trip_versions`` row. Availability updates invalidate the
current version but never delete it, and replanning marks the old version
``superseded`` instead of overwriting it.
"""

from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain.round_trip_contracts import RoundTripState, RoundTripVersionState
from domain.round_trip_planner import build_plan
from domain.round_trip_understanding import finalize_round_trip, interpret_round_trip

# Advisory locks serialize availability writers so sequence numbers cannot
# race; the UNIQUE(sailing_code, sequence) constraint remains the hard guard.
_AVAILABILITY_LOCK = 884310
_ROUND_TRIP_LOCK = 884311

_SAILING_COLUMNS = (
    "code,sailing_day,departure_minute,passenger_space,cycle_space,car_space,state,"
    "departure_dock,arrival_dock"
)


def create_round_trip(conn, *, utterance, service_day, context_scope, actor):
    row = conn.execute(
        """INSERT INTO ferry_round_trips(utterance,service_day,context_scope,requested_by)
           VALUES (%s,%s,%s,%s) RETURNING id,state""",
        (utterance, service_day, context_scope, actor),
    ).fetchone()
    job = enqueue(conn, "plan_ferry_round_trip", {"round_trip": row["id"]})
    return {**row, "job": job}


def resolve_round_trip(conn, round_trip_id, departure, arrival, actor):
    original = conn.execute(
        "SELECT id,utterance,service_day,context_scope,state,interpretation "
        "FROM ferry_round_trips WHERE id=%s",
        (round_trip_id,),
    ).fetchone()
    if original is None:
        raise DomainError(404, "往返查询不存在")
    if original["state"] != RoundTripState.CLARIFY:
        raise DomainError(409, "只有待澄清的往返查询接受补充码头")
    if not departure and not arrival:
        raise DomainError(422, "请至少补充一个码头")
    if original["interpretation"]["input_issues"]:
        raise DomainError(409, "先用新查询修正出行日期、钟点或车辆描述")
    for role, chosen in (("departure", departure), ("arrival", arrival)):
        if chosen is None:
            continue
        slot = original["interpretation"]["docks"][role]
        if slot["candidates"] and chosen not in slot["candidates"]:
            raise DomainError(409, "所选码头不在该查询的候选中")
        if not conn.execute("SELECT 1 FROM ferry_docks WHERE code=%s", (chosen,)).fetchone():
            raise DomainError(404, "所选码头不存在")
    intent = finalize_round_trip(original["interpretation"], departure, arrival)
    conn.execute(
        "UPDATE ferry_round_trips SET state=%s,interpretation=%s WHERE id=%s",
        (RoundTripState.QUEUED.value, Jsonb(intent), round_trip_id),
    )
    job = enqueue(conn, "plan_ferry_round_trip", {"round_trip": round_trip_id})
    return {"id": round_trip_id, "state": RoundTripState.QUEUED.value, "job": job}


def _next_version(conn, round_trip_id) -> int:
    row = conn.execute(
        "SELECT max(version_no) AS version_no FROM ferry_round_trip_versions WHERE round_trip_id=%s",
        (round_trip_id,),
    ).fetchone()
    return (row["version_no"] or 0) + 1


def _insert_version(conn, round_trip_id, state, plan, outbound, returning):
    version_no = _next_version(conn, round_trip_id)
    conn.execute(
        """INSERT INTO ferry_round_trip_versions
               (round_trip_id,version_no,state,outbound_sailing,return_sailing,plan)
           VALUES (%s,%s,%s,%s,%s,%s)
           RETURNING id,version_no,state""",
        (round_trip_id, version_no, state.value, outbound, returning, Jsonb(plan)),
    )
    return version_no


def plan_round_trip(conn, round_trip_id):
    """Worker entry point: interpret (or reuse) and append one version."""
    row = conn.execute(
        """SELECT id,utterance,service_day,context_scope,state,interpretation
           FROM ferry_round_trips WHERE id=%s FOR UPDATE""",
        (round_trip_id,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "往返查询不存在")
    if row["state"] != RoundTripState.QUEUED:
        raise DomainError(409, "往返查询已经处理或已撤回")
    if row["interpretation"] is None:
        from domain.alias_catalog import read_dictionary

        dictionary = read_dictionary(conn, row["context_scope"])
        intent = interpret_round_trip(row["utterance"], row["service_day"], dictionary)
        intent = finalize_round_trip(intent, None, None)
    else:
        intent = finalize_round_trip(row["interpretation"], None, None)

    if intent["clarifications"]:
        conn.execute(
            "UPDATE ferry_round_trips SET state=%s,interpretation=%s WHERE id=%s",
            (RoundTripState.CLARIFY.value, Jsonb(intent), round_trip_id),
        )
        return {"round_trip_id": round_trip_id, "state": RoundTripState.CLARIFY.value}

    plan = build_plan(conn, intent)
    if plan is None:
        _insert_version(
            conn, round_trip_id, RoundTripVersionState.NO_SAILING,
            {"reason": "no_eligible_pair", "passengers": intent["passengers"],
             "bicycles": intent["bicycles"]}, None, None,
        )
        conn.execute(
            "UPDATE ferry_round_trips SET state=%s,interpretation=%s WHERE id=%s",
            (RoundTripState.NO_SAILING.value, Jsonb(intent), round_trip_id),
        )
        return {"round_trip_id": round_trip_id, "state": RoundTripState.NO_SAILING.value}

    version_no = _insert_version(
        conn, round_trip_id, RoundTripVersionState.RECOMMENDED, plan,
        plan["outbound_sailing"], plan["return_sailing"],
    )
    conn.execute(
        "UPDATE ferry_round_trips SET state=%s,interpretation=%s WHERE id=%s",
        (RoundTripState.READY.value, Jsonb(intent), round_trip_id),
    )
    return {
        "round_trip_id": round_trip_id,
        "state": RoundTripState.READY.value,
        "version_no": version_no,
        "outbound_sailing": plan["outbound_sailing"],
        "return_sailing": plan["return_sailing"],
        "stay_minutes": plan["stay_minutes"],
    }


def record_availability(conn, *, sailing_code, sequence, passenger_space, cycle_space, actor):
    """Append a feed snapshot; reject stale sequence numbers outright."""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (_AVAILABILITY_LOCK,))
    sailing = conn.execute(
        f"SELECT {_SAILING_COLUMNS} FROM ferry_sailings WHERE code=%s",
        (sailing_code,),
    ).fetchone()
    if sailing is None:
        raise DomainError(404, "班次不存在")
    latest = conn.execute(
        "SELECT max(sequence) AS sequence FROM ferry_sailing_availability WHERE sailing_code=%s",
        (sailing_code,),
    ).fetchone()["sequence"]
    if latest is not None and sequence <= latest:
        raise DomainError(
            409,
            f"余位序号 {sequence} 已过期（当前最新为 {latest}），旧余位记录拒绝写入",
        )
    snapshot = conn.execute(
        """INSERT INTO ferry_sailing_availability
               (sailing_code,sequence,passenger_space,cycle_space,recorded_by)
           VALUES (%s,%s,%s,%s,%s)
           RETURNING id,sailing_code,sequence,passenger_space,cycle_space,recorded_at""",
        (sailing_code, sequence, passenger_space, cycle_space, actor),
    ).fetchone()

    # Any live recommendation touching this sailing is invalidated, but its
    # version row stays in history with the void reason attached.
    voided = conn.execute(
        """UPDATE ferry_round_trip_versions v SET state='void',
                  voided_at=now(), voided_reason=%s
           WHERE v.state='recommended'
             AND (v.outbound_sailing=%s OR v.return_sailing=%s)
           RETURNING v.round_trip_id""",
        (f"班次 {sailing_code} 余位更新（序号 {sequence}），原往返推荐作废", sailing_code, sailing_code),
    ).fetchall()
    for item in voided:
        conn.execute(
            "UPDATE ferry_round_trips SET state=%s WHERE id=%s",
            (RoundTripState.VOID.value, item["round_trip_id"]),
        )
    return {"availability": snapshot, "voided_round_trips": [row["round_trip_id"] for row in voided]}


def replan(conn, round_trip_id):
    """Build a fresh version from current availability; history is preserved."""
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (_ROUND_TRIP_LOCK,))
    row = conn.execute(
        "SELECT id,state,interpretation FROM ferry_round_trips WHERE id=%s FOR UPDATE",
        (round_trip_id,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "往返查询不存在")
    if row["state"] != RoundTripState.VOID:
        raise DomainError(409, "只有余位更新后已作废的往返查询可以重新推荐")
    if row["interpretation"] is None or row["interpretation"].get("clarifications"):
        raise DomainError(409, "往返问句尚未澄清，无法重新推荐")

    prior = conn.execute(
        """SELECT id,version_no,state FROM ferry_round_trip_versions
           WHERE round_trip_id=%s ORDER BY version_no DESC LIMIT 1""",
        (round_trip_id,),
    ).fetchone()
    if prior and prior["state"] == RoundTripVersionState.RECOMMENDED:
        conn.execute(
            "UPDATE ferry_round_trip_versions SET state='superseded' WHERE id=%s",
            (prior["id"],),
        )

    intent = row["interpretation"]
    plan = build_plan(conn, intent)
    if plan is None:
        _insert_version(
            conn, round_trip_id, RoundTripVersionState.NO_SAILING,
            {"reason": "no_eligible_pair", "passengers": intent["passengers"],
             "bicycles": intent["bicycles"]}, None, None,
        )
        conn.execute(
            "UPDATE ferry_round_trips SET state=%s WHERE id=%s",
            (RoundTripState.NO_SAILING.value, round_trip_id),
        )
        return {"id": round_trip_id, "state": RoundTripState.NO_SAILING.value}

    version_no = _insert_version(
        conn, round_trip_id, RoundTripVersionState.RECOMMENDED, plan,
        plan["outbound_sailing"], plan["return_sailing"],
    )
    conn.execute(
        "UPDATE ferry_round_trips SET state=%s WHERE id=%s",
        (RoundTripState.READY.value, round_trip_id),
    )
    return {
        "id": round_trip_id,
        "state": RoundTripState.READY.value,
        "version_no": version_no,
        "outbound_sailing": plan["outbound_sailing"],
        "return_sailing": plan["return_sailing"],
        "stay_minutes": plan["stay_minutes"],
    }


def round_trip_detail(conn, round_trip_id):
    inquiry = conn.execute(
        """SELECT id,utterance,service_day,context_scope,state,interpretation,created_at
           FROM ferry_round_trips WHERE id=%s""",
        (round_trip_id,),
    ).fetchone()
    if inquiry is None:
        raise DomainError(404, "往返查询不存在")
    versions = conn.execute(
        f"""SELECT v.id,v.version_no,v.state,v.outbound_sailing,v.return_sailing,v.plan,
                   v.created_at,v.voided_at,v.voided_reason,
                   o.departure_minute AS outbound_departure_minute,
                   o.passenger_space AS outbound_passenger_space,
                   o.cycle_space AS outbound_cycle_space,
                   o.state AS outbound_state,
                   r.departure_minute AS return_departure_minute,
                   r.passenger_space AS return_passenger_space,
                   r.cycle_space AS return_cycle_space,
                   r.state AS return_state
            FROM ferry_round_trip_versions v
            LEFT JOIN ferry_sailings o ON o.code=v.outbound_sailing
            LEFT JOIN ferry_sailings r ON r.code=v.return_sailing
            WHERE v.round_trip_id=%s ORDER BY v.version_no""",
        (round_trip_id,),
    ).fetchall()
    return {"round_trip": inquiry, "versions": versions}


def list_round_trips(conn, state):
    return conn.execute(
        """SELECT id,utterance,state,service_day,created_at FROM ferry_round_trips
           WHERE (%s::text IS NULL OR state=%s) ORDER BY id DESC LIMIT 50""",
        (state, state),
    ).fetchall()
