"""Offline tests for core/nearby.py and /console-api/nearby."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from core.gtfs_loader import load_gtfs
from core.nearby import haversine_km, lookup_area, nearest_stations, nearest_to_area
from server.console import app


def _station_coords(stop_id: str) -> tuple[float, float]:
    for row in load_gtfs().stops:
        if row.get("location_type") == "1" and row.get("stop_id") == stop_id:
            return float(row["stop_lat"]), float(row["stop_lon"])
    raise AssertionError(f"Stop {stop_id} not found in GTFS stops.txt")


def test_haversine_zero_for_same_point() -> None:
    assert haversine_km(12.97, 77.59, 12.97, 77.59) == pytest.approx(0.0, abs=1e-9)


def test_nearest_stations_returns_station_at_own_coords() -> None:
    for stop_id in ("SGRC", "BMSD"):
        lat, lon = _station_coords(stop_id)
        results = nearest_stations(lat, lon, limit=3)
        assert len(results) == 3
        assert results[0].stop_id == stop_id
        assert results[0].distance_km == 0.0
        assert results[0].distance_km <= results[1].distance_km <= results[2].distance_km


def test_invalid_coords_and_limit_raise() -> None:
    with pytest.raises(ValueError):
        nearest_stations(95.0, 77.6)
    with pytest.raises(ValueError):
        nearest_stations(12.9, 200.0)
    with pytest.raises(ValueError):
        nearest_stations(12.9, 77.6, limit=0)


def test_lookup_area_exact_alias_and_unknown() -> None:
    exact = lookup_area("Koramangala")
    assert exact is not None and exact.area == "Koramangala"

    alias = lookup_area("in HSR, Bengaluru!")
    assert alias is not None and alias.area == "HSR Layout"

    assert lookup_area("Atlantis Sector 9") is None
    assert lookup_area("") is None


@pytest.mark.parametrize("query,expected", [
    ("Kormangal", "Koramangala"),
    ("Koramangla", "Koramangala"),
    ("Jayanagar 4th block", "Jayanagar 4th Block"),
])
def test_lookup_area_spelling_variants(query: str, expected: str) -> None:
    match = lookup_area(query)
    assert match is not None
    assert match.area == expected


def test_lookup_area_fuzzy_does_not_guess_unrelated_name() -> None:
    assert lookup_area("Atlantis") is None


def test_nearest_to_area_koramangala() -> None:
    result = nearest_to_area("Koramangala", limit=3)
    assert result is not None
    match, stations = result
    assert match.area == "Koramangala"
    assert len(stations) == 3
    assert stations[0].distance_km <= stations[1].distance_km <= stations[2].distance_km


def test_console_nearby_endpoint() -> None:
    client = TestClient(app)

    lat, lon = _station_coords("SGRC")
    gps = client.get(f"/console-api/nearby?lat={lat}&lon={lon}&limit=2")
    assert gps.status_code == 200
    body = gps.json()
    assert body["source"] == "gps"
    assert len(body["stations"]) == 2
    assert body["stations"][0]["stop_id"] == "SGRC"

    area = client.get("/console-api/nearby?area=Koramangala&limit=3")
    assert area.status_code == 200
    assert area.json()["source"] == "area"
    assert area.json()["label"] == "Koramangala"
    assert len(area.json()["stations"]) == 3

    unknown = client.get("/console-api/nearby?area=Atlantis")
    assert unknown.status_code == 404

    missing = client.get("/console-api/nearby")
    assert missing.status_code == 422

    partial = client.get("/console-api/nearby?lat=12.93")
    assert partial.status_code == 422
