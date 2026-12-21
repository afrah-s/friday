"""Smoke test for loading the Namma Metro GTFS feed."""

from __future__ import annotations

from core.gtfs_loader import load_gtfs


def test_known_stops_exist() -> None:
    """Confirm SGRC (S.G. Palya) and BMSD (Delta Electronics Bommasandra) exist."""
    gtfs = load_gtfs()
    stops_by_id = {stop["stop_id"]: stop for stop in gtfs.stops}

    assert "SGRC" in stops_by_id, "Expected stop ID SGRC (S.G. Palya) in stops.txt"
    assert "BMSD" in stops_by_id, (
        "Expected stop ID BMSD (Delta Electronics Bommasandra) in stops.txt"
    )
