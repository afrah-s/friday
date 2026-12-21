"""Metro route planning from GTFS trips.txt and stop_times.txt."""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from functools import lru_cache

from core.gtfs_loader import load_gtfs


@dataclass(frozen=True)
class Leg:
    """A continuous single-line segment of a planned route."""

    line: str
    route_id: str
    from_station: str
    from_station_name: str
    to_station: str
    to_station_name: str
    stations_in_leg: int


@dataclass(frozen=True)
class Route:
    """A planned metro route between two parent stations."""

    origin_id: str
    destination_id: str
    legs: list[Leg]
    interchanges: list[str]
    interchange_names: list[str]
    stations_travelled: int


@dataclass(frozen=True)
class _TransitGraph:
    """Cached parent-station graph derived from GTFS tables."""

    parent_station_names: dict[str, str]
    line_names: dict[str, str]
    adjacency: dict[str, tuple[tuple[str, str], ...]]


@lru_cache(maxsize=1)
def _load_graph() -> _TransitGraph:
    """Build and cache the directed parent-station graph from GTFS data."""
    gtfs = load_gtfs()

    parent_of: dict[str, str] = {}
    parent_station_names: dict[str, str] = {}
    for stop in gtfs.stops:
        stop_id = stop["stop_id"]
        parent_id = stop.get("parent_station", "").strip()
        parent_of[stop_id] = parent_id if parent_id else stop_id
        if stop.get("location_type", "").strip() == "1":
            parent_station_names[stop_id] = stop["stop_name"]

    line_names: dict[str, str] = {}
    for route in gtfs.routes:
        route_id = route["route_id"]
        short_name = route.get("route_short_name", "").strip()
        long_name = route.get("route_long_name", "").strip()
        line_names[route_id] = short_name or long_name or route_id

    trip_to_route: dict[str, str] = {
        trip["trip_id"]: trip["route_id"] for trip in gtfs.trips
    }

    stop_sequences_by_trip: dict[str, list[tuple[int, str]]] = {}
    for row in gtfs.stop_times:
        trip_id = row["trip_id"]
        raw_stop_id = row["stop_id"]
        if raw_stop_id not in parent_of:
            raise ValueError(f"stop_times.txt references unknown stop_id: {raw_stop_id!r}")
        parent_stop_id = parent_of[raw_stop_id]
        stop_sequences_by_trip.setdefault(trip_id, []).append(
            (int(row["stop_sequence"]), parent_stop_id)
        )

    edge_sets: dict[str, set[tuple[str, str]]] = {}
    for trip_id, sequence in stop_sequences_by_trip.items():
        route_id = trip_to_route.get(trip_id)
        if route_id is None:
            raise ValueError(f"stop_times.txt references unknown trip_id: {trip_id!r}")
        ordered = sorted(sequence, key=lambda item: item[0])
        for (_, from_parent), (_, to_parent) in zip(ordered, ordered[1:]):
            if from_parent == to_parent:
                continue
            edge_sets.setdefault(from_parent, set()).add((to_parent, route_id))

    adjacency: dict[str, tuple[tuple[str, str], ...]] = {
        node: tuple(sorted(edges)) for node, edges in edge_sets.items()
    }
    return _TransitGraph(
        parent_station_names=parent_station_names,
        line_names=line_names,
        adjacency=adjacency,
    )


def _build_route(
    origin_id: str,
    dest_id: str,
    steps: list[tuple[str, str, str]],
    graph: _TransitGraph,
) -> Route:
    """Collapse directed (from_station, to_station, route_id) hops into Legs."""
    legs: list[Leg] = []
    interchanges: list[str] = []
    interchange_names: list[str] = []

    leg_route_id = steps[0][2]
    leg_start = steps[0][0]
    leg_end = steps[0][1]
    leg_count = 1

    for from_station, to_station, route_id in steps[1:]:
        if route_id == leg_route_id:
            leg_end = to_station
            leg_count += 1
        else:
            legs.append(
                Leg(
                    line=graph.line_names[leg_route_id],
                    route_id=leg_route_id,
                    from_station=leg_start,
                    from_station_name=graph.parent_station_names[leg_start],
                    to_station=leg_end,
                    to_station_name=graph.parent_station_names[leg_end],
                    stations_in_leg=leg_count,
                )
            )
            interchanges.append(from_station)
            interchange_names.append(graph.parent_station_names[from_station])
            leg_route_id = route_id
            leg_start = from_station
            leg_end = to_station
            leg_count = 1

    legs.append(
        Leg(
            line=graph.line_names[leg_route_id],
            route_id=leg_route_id,
            from_station=leg_start,
            from_station_name=graph.parent_station_names[leg_start],
            to_station=leg_end,
            to_station_name=graph.parent_station_names[leg_end],
            stations_in_leg=leg_count,
        )
    )

    total_stations = sum(leg.stations_in_leg for leg in legs)
    return Route(
        origin_id=origin_id,
        destination_id=dest_id,
        legs=legs,
        interchanges=interchanges,
        interchange_names=interchange_names,
        stations_travelled=total_stations,
    )


def plan_route(origin_id: str, dest_id: str) -> Route:
    """Plan the route with fewest interchanges, then fewest stations travelled.

    Args:
        origin_id: Parent station stop_id for the origin.
        dest_id: Parent station stop_id for the destination.

    Returns:
        Route containing ordered legs, interchange stations, and total stations
        travelled (excluding the boarding station).

    Raises:
        ValueError: If either stop ID is unknown (or not a parent station),
            if origin equals destination, or if no route connects them.
    """
    graph = _load_graph()

    if origin_id not in graph.parent_station_names:
        raise ValueError(f"Unknown parent station stop_id: {origin_id!r}")
    if dest_id not in graph.parent_station_names:
        raise ValueError(f"Unknown parent station stop_id: {dest_id!r}")
    if origin_id == dest_id:
        raise ValueError(
            f"Origin and destination must be different stations (got {origin_id!r})."
        )

    # State is (station_id, active_route_id); priority is (changes, stations).
    State = tuple[str, str | None]
    start_state: State = (origin_id, None)
    best_cost: dict[State, tuple[int, int]] = {start_state: (0, 0)}
    previous: dict[State, tuple[State, str]] = {}

    queue: list[tuple[int, int, str, str, State]] = [
        (0, 0, origin_id, "", start_state)
    ]

    found_state: State | None = None
    while queue:
        changes, stations, _, _, state = heapq.heappop(queue)
        if (changes, stations) != best_cost.get(state):
            continue

        current_station, current_route = state
        if current_station == dest_id:
            found_state = state
            break

        for next_station, next_route in graph.adjacency.get(current_station, ()):
            added_change = (
                0 if current_route is None or current_route == next_route else 1
            )
            new_cost = (changes + added_change, stations + 1)
            next_state: State = (next_station, next_route)

            existing = best_cost.get(next_state)
            if existing is None or new_cost < existing:
                best_cost[next_state] = new_cost
                previous[next_state] = (state, next_route)
                heapq.heappush(
                    queue,
                    (new_cost[0], new_cost[1], next_station, next_route, next_state),
                )

    if found_state is None:
        raise ValueError(f"No route found from {origin_id!r} to {dest_id!r}.")

    steps: list[tuple[str, str, str]] = []
    cursor = found_state
    while cursor != start_state:
        prev_state, route_id = previous[cursor]
        steps.append((prev_state[0], cursor[0], route_id))
        cursor = prev_state
    steps.reverse()

    return _build_route(origin_id, dest_id, steps, graph)
