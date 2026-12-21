"""Pydantic schemas and tool wrappers for the Friday agent.

Wraps the existing functions in core/stations.py, core/routes.py, and
core/fares.py unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError

from core.fares import FARE_DATE, FARE_FILE
from core.fares import get_fare as core_get_fare
from core.routes import plan_route as core_plan_route
from core.stations import station_lookup as core_station_lookup


class StationLookupInput(BaseModel):
    """Input for the station_lookup tool."""

    text: str = Field(
        ...,
        min_length=1,
        description="Station name or partial name to match against GTFS stops.txt.",
    )


class StationCandidate(BaseModel):
    """A matching parent station candidate from GTFS stops.txt."""

    stop_id: str = Field(..., min_length=1)
    stop_name: str = Field(..., min_length=1)
    match_type: str = Field(..., min_length=1)
    ambiguous: bool = False


class StationLookupOutput(BaseModel):
    """Output from the station_lookup tool."""

    text: str
    candidates: list[StationCandidate] = Field(default_factory=list)
    ambiguous: bool = False
    error: str | None = None


class PlanRouteInput(BaseModel):
    """Input for the plan_route tool."""

    origin_id: str = Field(
        ...,
        min_length=1,
        description="Origin parent station stop_id returned by station_lookup.",
    )
    dest_id: str = Field(
        ...,
        min_length=1,
        description="Destination parent station stop_id returned by station_lookup.",
    )


class RouteLeg(BaseModel):
    """A continuous single-line segment in a metro route."""

    line: str = Field(..., min_length=1)
    route_id: str = Field(..., min_length=1)
    from_station: str = Field(..., min_length=1)
    from_station_name: str = Field(..., min_length=1)
    to_station: str = Field(..., min_length=1)
    to_station_name: str = Field(..., min_length=1)
    stations_in_leg: int = Field(..., ge=0)


class Interchange(BaseModel):
    """A line transfer between consecutive route legs."""

    stop_id: str = Field(..., min_length=1)
    stop_name: str = Field(..., min_length=1)
    from_line: str = Field(..., min_length=1)
    to_line: str = Field(..., min_length=1)


class PlanRouteOutput(BaseModel):
    """Output from the plan_route tool."""

    origin_id: str
    dest_id: str
    legs: list[RouteLeg] = Field(default_factory=list)
    interchanges: list[Interchange] = Field(default_factory=list)
    stations_travelled: int = Field(
        default=0,
        ge=0,
        description="Total stations travelled, excluding the boarding station.",
    )
    times_are_approximate: Literal[True] = True
    error: str | None = None


class GetFareInput(BaseModel):
    """Input for the get_fare tool."""

    model_config = ConfigDict(strict=True)

    stations_travelled: StrictInt = Field(
        ...,
        ge=0,
        description="Total stations travelled, excluding the boarding station.",
    )
    same_station: StrictBool = Field(
        default=False,
        description="Whether entry and exit occur at the same station.",
    )


class GetFareOutput(BaseModel):
    """Output from the get_fare tool."""

    stations_travelled: int = Field(..., ge=0)
    same_station: bool = False
    fare_rs: int | None = Field(default=None, ge=0)
    fare_chart_date: str | None = Field(
        default=None,
        description="Effective ISO date of the fare CSV used for lookup.",
    )
    source_file: str | None = Field(
        default=None,
        description="Filename of the fare CSV used for lookup.",
    )
    error: str | None = None


def station_lookup(text: str) -> StationLookupOutput:
    """Wrap core.stations.station_lookup with Pydantic validation."""
    try:
        validated = StationLookupInput(text=text)
    except ValidationError as exc:
        return StationLookupOutput(text=text, error=f"Invalid input: {exc}")

    try:
        raw_candidates = core_station_lookup(validated.text)
    except (ValueError, FileNotFoundError) as exc:
        return StationLookupOutput(text=validated.text, error=str(exc))

    candidates = [
        StationCandidate(
            stop_id=c.stop_id,
            stop_name=c.stop_name,
            match_type=c.match_type,
            ambiguous=c.ambiguous,
        )
        for c in raw_candidates
    ]
    if not candidates:
        return StationLookupOutput(
            text=validated.text,
            candidates=[],
            ambiguous=False,
            error=f"No parent station found matching {validated.text!r}.",
        )

    is_ambiguous = len(candidates) > 1 or any(c.ambiguous for c in candidates)
    return StationLookupOutput(
        text=validated.text,
        candidates=candidates,
        ambiguous=is_ambiguous,
    )


def plan_route(origin_id: str, dest_id: str) -> PlanRouteOutput:
    """Wrap core.routes.plan_route with Pydantic validation."""
    try:
        validated = PlanRouteInput(origin_id=origin_id, dest_id=dest_id)
    except ValidationError as exc:
        return PlanRouteOutput(
            origin_id=origin_id,
            dest_id=dest_id,
            error=f"Invalid input: {exc}",
        )

    try:
        route = core_plan_route(validated.origin_id, validated.dest_id)
    except (ValueError, FileNotFoundError) as exc:
        return PlanRouteOutput(
            origin_id=validated.origin_id,
            dest_id=validated.dest_id,
            error=str(exc),
        )

    legs = [
        RouteLeg(
            line=leg.line,
            route_id=leg.route_id,
            from_station=leg.from_station,
            from_station_name=leg.from_station_name,
            to_station=leg.to_station,
            to_station_name=leg.to_station_name,
            stations_in_leg=leg.stations_in_leg,
        )
        for leg in route.legs
    ]
    interchanges = [
        Interchange(
            stop_id=stop_id,
            stop_name=stop_name,
            from_line=route.legs[idx].line,
            to_line=route.legs[idx + 1].line,
        )
        for idx, (stop_id, stop_name) in enumerate(
            zip(route.interchanges, route.interchange_names)
        )
    ]
    return PlanRouteOutput(
        origin_id=route.origin_id,
        dest_id=route.destination_id,
        legs=legs,
        interchanges=interchanges,
        stations_travelled=route.stations_travelled,
    )


def get_fare(stations_travelled: int, same_station: bool = False) -> GetFareOutput:
    """Wrap core.fares.get_fare with Pydantic validation."""
    try:
        validated = GetFareInput(
            stations_travelled=stations_travelled,
            same_station=same_station,
        )
    except ValidationError as exc:
        return GetFareOutput(
            stations_travelled=stations_travelled if isinstance(stations_travelled, int) and not isinstance(stations_travelled, bool) and stations_travelled >= 0 else 0,
            same_station=same_station if isinstance(same_station, bool) else False,
            error=f"Invalid input: {exc}",
        )

    try:
        fare_rs = core_get_fare(
            validated.stations_travelled,
            same_station=validated.same_station,
        )
    except FileNotFoundError as exc:
        return GetFareOutput(
            stations_travelled=validated.stations_travelled,
            same_station=validated.same_station,
            error=str(exc),
        )
    except ValueError as exc:
        return GetFareOutput(
            stations_travelled=validated.stations_travelled,
            same_station=validated.same_station,
            fare_chart_date=FARE_DATE.isoformat(),
            source_file=FARE_FILE.name,
            error=str(exc),
        )

    return GetFareOutput(
        stations_travelled=validated.stations_travelled,
        same_station=validated.same_station,
        fare_rs=fare_rs,
        fare_chart_date=FARE_DATE.isoformat(),
        source_file=FARE_FILE.name,
    )


def _function_schema(name: str, description: str, model: type[BaseModel]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": model.model_json_schema(),
        },
    }


TOOL_SCHEMAS: list[dict[str, Any]] = [
    _function_schema(
        "station_lookup",
        "Look up matching Namma Metro parent stations in GTFS stops.txt.",
        StationLookupInput,
    ),
    _function_schema(
        "plan_route",
        "Plan the route with fewest interchanges, then fewest stations travelled, between two parent stop IDs.",
        PlanRouteInput,
    ),
    _function_schema(
        "get_fare",
        "Look up the base fare in rupees from the official BMRCL fare CSV.",
        GetFareInput,
    ),
]

_TOOL_REGISTRY: dict[str, tuple[type[BaseModel], Callable[..., BaseModel]]] = {
    "station_lookup": (StationLookupInput, station_lookup),
    "plan_route": (PlanRouteInput, plan_route),
    "get_fare": (GetFareInput, get_fare),
}


def execute_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Validate tool arguments with Pydantic and execute the registered tool."""
    entry = _TOOL_REGISTRY.get(name)
    if entry is None:
        return {"error": f"Unknown tool: {name!r}"}

    input_model, handler = entry
    try:
        validated = input_model.model_validate(arguments)
    except ValidationError as exc:
        return {"error": f"Invalid arguments for {name}: {exc}"}

    output = handler(**validated.model_dump())
    return output.model_dump()
