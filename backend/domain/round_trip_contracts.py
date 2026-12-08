"""Request bodies and state vocabulary for same-day round-trip planning."""

from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class RoundTripState(StrEnum):
    QUEUED = "queued"
    CLARIFY = "clarify"
    READY = "ready"
    NO_SAILING = "no_sailing"
    VOID = "void"


class RoundTripVersionState(StrEnum):
    RECOMMENDED = "recommended"
    SUPERSEDED = "superseded"
    VOID = "void"
    NO_SAILING = "no_sailing"


class RoundTripQuestion(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    utterance: str = Field(min_length=2, max_length=200)
    service_day: date
    context_scope: Literal["bay", "island"] | None = None


class RoundTripDockChoice(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    departure: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_-]{1,15}$")
    arrival: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_-]{1,15}$")


class AvailabilityUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    sailing_code: str = Field(pattern=r"^[A-Z0-9][A-Z0-9_-]{1,23}$")
    sequence: int = Field(ge=1)
    passenger_space: int = Field(ge=0, le=32767)
    cycle_space: int = Field(ge=0, le=32767)
