"""Tests for station name resolution against GTFS stops.txt."""

from __future__ import annotations

import pytest

from core.gtfs_loader import load_gtfs
from core.stations import station_lookup


def test_delta_bommasandra_resolves_to_bmsd() -> None:
    """'Delta Bommasandra' resolves uniquely to BMSD."""
    results = station_lookup("Delta Bommasandra")
    assert len(results) == 1
    assert results[0].stop_id == "BMSD"
    assert results[0].ambiguous is False


def test_bommasandra_resolves_to_bmsd() -> None:
    """'Bommasandra' resolves uniquely to BMSD."""
    results = station_lookup("Bommasandra")
    assert len(results) == 1
    assert results[0].stop_id == "BMSD"
    assert results[0].ambiguous is False


def test_sg_palya_variants_resolve_to_sgrc() -> None:
    """'SG Palya' and 'S.G. Palya' both resolve uniquely to SGRC."""
    for query in ("SG Palya", "S.G. Palya"):
        results = station_lookup(query)
        assert len(results) == 1, f"Expected 1 match for {query!r}, got {results}"
        assert results[0].stop_id == "SGRC"
        assert results[0].ambiguous is False


def test_normalisation_strips_filler_words_and_punctuation() -> None:
    """Filler words ('metro', 'station', 'stop') and punctuation are ignored."""
    results = station_lookup("  S.G.  Palya  Metro Station! ")
    assert len(results) == 1
    assert results[0].stop_id == "SGRC"
    assert results[0].ambiguous is False


def test_unknown_station_returns_empty_list() -> None:
    """Unknown or blank queries return no candidates."""
    assert station_lookup("Atlantis Central") == []
    assert station_lookup("   metro station  ") == []


def test_ambiguous_name_returns_all_matches_with_flag() -> None:
    """'Kadugodi' matches multiple parent stations in stops.txt with ambiguous=True."""
    results = station_lookup("Kadugodi")
    assert len(results) == 2
    assert {c.stop_name for c in results} == {
        "Kadugodi Tree Park",
        "Whitefield (Kadugodi)",
    }
    assert all(c.ambiguous is True for c in results)


def test_returns_only_parent_stations() -> None:
    """Returned stop IDs must all have location_type == '1' in stops.txt."""
    gtfs = load_gtfs()
    location_types = {stop["stop_id"]: stop.get("location_type", "") for stop in gtfs.stops}

    for query in ("Delta Bommasandra", "Bommasandra", "SG Palya", "Kadugodi", "Agrahara"):
        results = station_lookup(query)
        assert results, f"Expected at least one result for {query!r}"
        assert all(location_types[c.stop_id] == "1" for c in results)


def test_sir_m_visvesvaraya_returns_single_station() -> None:
    """'Sir M. Visvesvaraya' resolves uniquely and is not ambiguous."""
    results = station_lookup("Sir M. Visvesvaraya")
    assert len(results) == 1
    assert results[0].stop_name == "Sir M. Visvesvaraya Stn., Central College"
    assert results[0].ambiguous is False


def test_swami_vivekananda_road_returns_single_station() -> None:
    """'Swami Vivekananda Road' resolves uniquely and is not ambiguous."""
    results = station_lookup("Swami Vivekananda Road")
    assert len(results) == 1
    assert results[0].stop_name == "Swami Vivekananda Road"
    assert results[0].ambiguous is False


def test_jayadeva_hospital_and_jayadeva() -> None:
    """'Jayadeva Hospital' and 'Jayadeva' both resolve uniquely to Jayadeva Hospital."""
    full_results = station_lookup("Jayadeva Hospital")
    assert len(full_results) == 1
    assert full_results[0].stop_name == "Jayadeva Hospital"
    assert full_results[0].ambiguous is False

    short_results = station_lookup("Jayadeva")
    assert len(short_results) == 1
    assert short_results[0].stop_name == "Jayadeva Hospital"
    assert short_results[0].match_type == "token"
    assert short_results[0].ambiguous is False


@pytest.mark.parametrize(
    ("query", "expected_name"),
    [
        ("mg road", "Mahatma Gandhi Road"),
        ("sv road", "Swami Vivekananda Road"),
        ("rv road", "Rashtreeya Vidyalaya Road"),
        ("kr market", "Krishna Rajendra Market"),
        ("kr puram", "Krishnarajapura"),
    ],
)
def test_abbreviations_map_to_single_station(query: str, expected_name: str) -> None:
    """Each configured abbreviation resolves uniquely to its expected station."""
    results = station_lookup(query)
    assert len(results) == 1
    assert results[0].stop_name == expected_name
    assert results[0].match_type == "abbreviation"
    assert results[0].ambiguous is False


def test_ab_road_does_not_match_unrelated_station() -> None:
    """'A B Road' does not match any unrelated station."""
    assert station_lookup("A B Road") == []


def test_exact_and_token_matches_skip_substring_fallback() -> None:
    """Substring fallback does not run when an exact or token match exists."""
    exact_results = station_lookup("Kengeri")
    assert len(exact_results) == 1
    assert exact_results[0].stop_name == "Kengeri"
    assert exact_results[0].match_type == "exact"
    assert exact_results[0].ambiguous is False

    token_results = station_lookup("Palya")
    assert {c.stop_name for c in token_results} == {
        "N.S. Palya - J.P. Nagar 4th Phase",
        "S.G. Palya (Suddagunte Palya)",
    }
    assert all(c.match_type == "token" for c in token_results)
    assert all(c.ambiguous is True for c in token_results)
