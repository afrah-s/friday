"""Golden and error-handling tests for metro route planning."""

from __future__ import annotations

import pytest

from core.routes import plan_route
from core.stations import station_lookup


def _resolve_single(query: str) -> str:
    candidates = station_lookup(query)
    assert len(candidates) == 1, f"Expected 1 candidate for {query!r}, got {candidates}"
    assert candidates[0].ambiguous is False
    return candidates[0].stop_id


def test_sg_palya_to_bommasandra_golden() -> None:
    """SG Palya -> Delta Electronics Bommasandra: Pink, JDHP, Yellow, 14 stations."""
    origin_id = _resolve_single("SG Palya")
    dest_id = _resolve_single("Delta Bommasandra")

    route = plan_route(origin_id, dest_id)

    assert [leg.line for leg in route.legs] == ["Pink", "Yellow"]
    assert route.interchanges == ["JDHP"]
    assert route.interchange_names == ["Jayadeva Hospital"]
    assert route.legs[0].from_station == origin_id
    assert route.legs[0].to_station == "JDHP"
    assert route.legs[1].from_station == "JDHP"
    assert route.legs[1].to_station == dest_id
    assert sum(leg.stations_in_leg for leg in route.legs) == route.stations_travelled
    assert route.stations_travelled == 14


def test_sir_m_visvesvaraya_to_swami_vivekananda_road_golden() -> None:
    """Sir M. Visvesvaraya -> Swami Vivekananda Road: Purple, 7 stations."""
    origin_id = _resolve_single("Sir M. Visvesvaraya")
    dest_id = _resolve_single("Swami Vivekananda Road")

    route = plan_route(origin_id, dest_id)

    assert [leg.line for leg in route.legs] == ["Purple"]
    assert route.interchanges == []
    assert route.legs[0].from_station == origin_id
    assert route.legs[0].to_station == dest_id
    assert route.legs[0].stations_in_leg == 7
    assert route.stations_travelled == 7


def test_same_origin_and_destination_raises() -> None:
    """Planning a route from a station to itself raises ValueError."""
    origin_id = _resolve_single("SG Palya")
    with pytest.raises(ValueError):
        plan_route(origin_id, origin_id)


def test_unknown_stop_id_raises() -> None:
    """Unknown origin or destination stop ID raises ValueError."""
    valid_id = _resolve_single("SG Palya")
    with pytest.raises(ValueError):
        plan_route("UNKNOWN_STOP", valid_id)
    with pytest.raises(ValueError):
        plan_route(valid_id, "UNKNOWN_STOP")
