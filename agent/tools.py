"""Pydantic schemas for Friday agent tool inputs and outputs.

Tool execution logic will be wired up in a later step.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

TimeBand = Literal["peak", "non_peak"]
CardType = Literal["standard", "smart_card", "ncmc"]


class StationLookupInput(BaseModel):
    """Input for the station_lookup tool."""

    query: str = Field(
        ...,
        min_length=1,
        description="Station name or partial name to match against GTFS stops.txt.",
    )


class StationCandidate(BaseModel):
    """A matching station candidate returned from GTFS stops.txt."""

    stop_id: str = Field(..., min_length=1, description="GTFS stop_id for the station.")
    stop_name: str = Field(..., min_length=1, description="GTFS stop_name for the station.")
    parent_station: str | None = Field(
        default=None,
        description="GTFS parent_station ID when present.",
    )


class StationLookupOutput(BaseModel):
    """Output from the station_lookup tool."""

    query: str
    candidates: list[StationCandidate] = Field(default_factory=list)
    ambiguous: bool = False
    error: str | None = None


class PlanRouteInput(BaseModel):
    """Input for the plan_route tool."""

    origin_id: str = Field(..., min_length=1, description="Origin parent station stop_id.")
    destination_id: str = Field(
        ...,
        min_length=1,
        description="Destination parent station stop_id.",
    )


class RouteLeg(BaseModel):
    """A single continuous line segment in a metro route."""

    line: str = Field(..., min_length=1, description="Line or route name from GTFS.")
    route_id: str | None = Field(default=None, description="GTFS route_id when present.")
    from_stop_id: str = Field(..., min_length=1)
    from_stop_name: str = Field(..., min_length=1)
    to_stop_id: str = Field(..., min_length=1)
    to_stop_name: str = Field(..., min_length=1)
    stop_count: int = Field(..., ge=0, description="Stations travelled on this leg.")


class Interchange(BaseModel):
    """A line transfer between consecutive route legs."""

    stop_id: str = Field(..., min_length=1)
    stop_name: str = Field(..., min_length=1)
    from_line: str = Field(..., min_length=1)
    to_line: str = Field(..., min_length=1)


class PlanRouteOutput(BaseModel):
    """Output from the plan_route tool."""

    origin_id: str
    destination_id: str
    legs: list[RouteLeg] = Field(default_factory=list)
    interchanges: list[Interchange] = Field(default_factory=list)
    stations_travelled: int = Field(
        default=0,
        ge=0,
        description="Total stations travelled, excluding the boarding station.",
    )
    approximate_duration_minutes: int | None = Field(default=None, ge=0)
    times_are_approximate: Literal[True] = True
    error: str | None = None


class GetFareInput(BaseModel):
    """Input for the get_fare tool."""

    stations_travelled: int = Field(
        ...,
        ge=0,
        description="Total stations travelled, excluding the boarding station.",
    )
    same_station: bool = Field(
        default=False,
        description="Whether entry and exit occur at the same station.",
    )
    time_band: TimeBand | None = Field(
        default=None,
        description="Optional travel time band used for discount rules.",
    )
    card_type: CardType | None = Field(
        default=None,
        description="Optional payment instrument used for discount rules.",
    )
    is_sunday_or_holiday: bool = Field(
        default=False,
        description="Whether travel falls on a Sunday or eligible national holiday.",
    )


class GetFareOutput(BaseModel):
    """Output from the get_fare tool."""

    stations_travelled: int = Field(..., ge=0)
    same_station: bool = False
    base_fare_inr: float | None = Field(default=None, ge=0)
    discount_percent: float = Field(default=0.0, ge=0.0, le=100.0)
    final_fare_inr: float | None = Field(default=None, ge=0)
    fare_chart_date: str | None = Field(
        default=None,
        description="Effective date of the fare CSV used for lookup.",
    )
    discount_unverified: bool = Field(
        default=True,
        description="Flags whether discount rules remain unverified against official text.",
    )
    open_items: list[str] = Field(default_factory=list)
    error: str | None = None
