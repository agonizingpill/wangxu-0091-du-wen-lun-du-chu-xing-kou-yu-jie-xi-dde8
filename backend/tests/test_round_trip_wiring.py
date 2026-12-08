"""Wiring checks that do not require a running database or HTTP client."""

import pytest
from fastapi.routing import APIRoute
from pydantic import ValidationError

from domain.round_trip_contracts import (
    AvailabilityUpdate,
    RoundTripDockChoice,
    RoundTripQuestion,
    RoundTripState,
    RoundTripVersionState,
)


def test_router_registers_round_trip_endpoints():
    from main import app

    paths = {route.path for route in app.routes if isinstance(route, APIRoute)}
    assert "/round-trips" in paths
    assert "/round-trips/{round_trip_id}" in paths
    assert "/round-trips/{round_trip_id}/resolve" in paths
    assert "/round-trips/{round_trip_id}/replan" in paths
    assert "/round-trips/availability" in paths


def test_question_contract_rejects_bad_utterance():
    with pytest.raises(ValidationError):
        RoundTripQuestion(utterance="x", service_day="2026-12-04")
    question = RoundTripQuestion(
        utterance="明早从南岸去石港岛当天来回", service_day="2026-12-03"
    )
    assert question.context_scope is None


def test_availability_contract_bounds():
    update = AvailabilityUpdate(
        sailing_code="I-SW-170", sequence=3, passenger_space=0, cycle_space=0
    )
    assert update.sequence == 3
    with pytest.raises(ValidationError):
        AvailabilityUpdate(
            sailing_code="I-SW-170", sequence=0, passenger_space=1, cycle_space=1
        )
    with pytest.raises(ValidationError):
        AvailabilityUpdate(
            sailing_code="lowercase", sequence=1, passenger_space=1, cycle_space=1
        )


def test_dock_choice_pattern():
    assert RoundTripDockChoice(departure="SOUTH", arrival=None).arrival is None
    with pytest.raises(ValidationError):
        RoundTripDockChoice(departure="south")


def test_state_vocabulary_covers_void_lifecycle():
    assert RoundTripState.VOID == "void"
    assert RoundTripVersionState.SUPERSEDED == "superseded"
    assert RoundTripVersionState.NO_SAILING == "no_sailing"
