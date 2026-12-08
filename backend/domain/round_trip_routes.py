"""Same-day round-trip questions, availability feeds and replan endpoints."""

from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain.round_trip_contracts import (
    AvailabilityUpdate,
    RoundTripDockChoice,
    RoundTripQuestion,
    RoundTripState,
)
from domain.round_trips import (
    create_round_trip,
    list_round_trips,
    record_availability,
    replan,
    resolve_round_trip,
    round_trip_detail,
)

router = APIRouter(prefix="/round-trips", tags=["Round-trip planning"])


@router.get("")
def list_questions(state: RoundTripState | None = None, _user=Depends(allow())):
    with transaction() as conn:
        rows = list_round_trips(conn, state.value if state else None)
    return {"round_trips": rows}


@router.get("/{round_trip_id}")
def read_question(round_trip_id: int, _user=Depends(allow())):
    with transaction() as conn:
        return round_trip_detail(conn, round_trip_id)


@router.post("", status_code=202)
def submit_question(data: RoundTripQuestion, user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return create_round_trip(
            conn, utterance=data.utterance, service_day=data.service_day,
            context_scope=data.context_scope, actor=user["id"],
        )


@router.post("/{round_trip_id}/resolve", status_code=202)
def clarify_question(
    round_trip_id: int, data: RoundTripDockChoice, user=Depends(allow("operator", "admin"))
):
    with transaction() as conn:
        return resolve_round_trip(conn, round_trip_id, data.departure, data.arrival, user["id"])


@router.post("/{round_trip_id}/replan", status_code=202)
def replan_question(round_trip_id: int, user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return replan(conn, round_trip_id)


@router.post("/availability", status_code=201)
def push_availability(data: AvailabilityUpdate, user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return record_availability(
            conn, sailing_code=data.sailing_code, sequence=data.sequence,
            passenger_space=data.passenger_space, cycle_space=data.cycle_space,
            actor=user["id"],
        )
