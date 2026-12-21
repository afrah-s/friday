"""Station name lookup against GTFS stops.txt parent stations."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache

from core.gtfs_loader import load_gtfs

FILLER_WORDS: frozenset[str] = frozenset({"station", "stn", "metro", "stop"})

# Linguistic name-to-name abbreviations only (never station IDs).
ABBREVIATIONS: dict[str, str] = {
    "mg road": "mahatma gandhi road",
    "sv road": "swami vivekananda road",
    "rv road": "rashtreeya vidyalaya road",
    "kr market": "krishna rajendra market",
    "kr puram": "krishnarajapura",
}

_PAREN_RE = re.compile(r"\([^)]*\)")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class Candidate:
    """A matching parent station candidate from GTFS stops.txt."""

    stop_id: str
    stop_name: str
    match_type: str
    ambiguous: bool = False


def _collapse_initials(tokens: list[str]) -> list[str]:
    """Merge consecutive single-letter tokens (e.g. ['s', 'g', 'palya'] -> ['sg', 'palya'])."""
    merged: list[str] = []
    index = 0
    while index < len(tokens):
        if len(tokens[index]) == 1 and tokens[index].isalpha():
            end = index + 1
            while end < len(tokens) and len(tokens[end]) == 1 and tokens[end].isalpha():
                end += 1
            if end - index > 1:
                merged.append("".join(tokens[index:end]))
            else:
                merged.append(tokens[index])
            index = end
        else:
            merged.append(tokens[index])
            index += 1
    return merged


def normalise_name(text: str) -> str:
    """Lowercase, strip punctuation, collapse spaces/initials, and drop filler words."""
    lowered = text.lower()
    cleaned = _NON_ALNUM_RE.sub(" ", lowered)
    tokens = [tok for tok in cleaned.split() if tok and tok not in FILLER_WORDS]
    return " ".join(_collapse_initials(tokens))


@lru_cache(maxsize=1)
def _load_parent_stations() -> tuple[Mapping[str, str], ...]:
    """Load and cache parent station rows (location_type == '1') from GTFS stops.txt."""
    gtfs = load_gtfs()
    return tuple(
        stop for stop in gtfs.stops if stop.get("location_type", "").strip() == "1"
    )


def _station_forms(stop_name: str) -> tuple[str, str, set[str]]:
    """Return (full_normalised, primary_normalised_without_parens, full_tokens)."""
    full_norm = normalise_name(stop_name)
    primary_raw = _PAREN_RE.sub(" ", stop_name)
    primary_norm = normalise_name(primary_raw)
    return full_norm, primary_norm, set(full_norm.split())


def _build_results(matches: dict[str, tuple[str, str]]) -> list[Candidate]:
    """Convert matched stop_id -> (stop_name, match_type) into sorted Candidates."""
    is_ambiguous = len(matches) > 1
    ordered = sorted(matches.items(), key=lambda item: (item[1][0], item[0]))
    return [
        Candidate(
            stop_id=stop_id,
            stop_name=stop_name,
            match_type=match_type,
            ambiguous=is_ambiguous,
        )
        for stop_id, (stop_name, match_type) in ordered
    ]


def station_lookup(
    text: str,
    stops: Sequence[Mapping[str, str]] | None = None,
) -> list[Candidate]:
    """Look up parent stations (location_type = 1) matching the given text.

    Returns:
        - A single-element list (ambiguous=False) for a unique match.
        - All matching candidates (ambiguous=True) when multiple stations match.
        - An empty list when no parent station matches or input normalises to empty.
    """
    norm_query = normalise_name(text)
    if not norm_query:
        return []

    query_variants: list[tuple[str, bool]] = [(norm_query, False)]
    expanded = ABBREVIATIONS.get(norm_query)
    if expanded and expanded != norm_query:
        query_variants.append((expanded, True))

    if stops is None:
        parent_stations: Sequence[Mapping[str, str]] = _load_parent_stations()
    else:
        parent_stations = [
            stop for stop in stops if stop.get("location_type", "").strip() == "1"
        ]

    indexed = [
        (stop["stop_id"], stop["stop_name"], *_station_forms(stop["stop_name"]))
        for stop in parent_stations
    ]

    # Tier 1: exact match on full normalised name or primary name (without parentheses).
    exact_matches: dict[str, tuple[str, str]] = {}
    for q_text, is_abbrev in query_variants:
        match_label = "abbreviation" if is_abbrev else "exact"
        for stop_id, stop_name, full_norm, primary_norm, _ in indexed:
            if q_text == full_norm or q_text == primary_norm:
                exact_matches.setdefault(stop_id, (stop_name, match_label))
    if exact_matches:
        return _build_results(exact_matches)

    # Tier 2: all normalised query tokens present in station tokens.
    token_matches: dict[str, tuple[str, str]] = {}
    for q_text, is_abbrev in query_variants:
        q_tokens = set(q_text.split())
        if not q_tokens:
            continue
        match_label = "abbreviation" if is_abbrev else "token"
        for stop_id, stop_name, _, _, station_tokens in indexed:
            if q_tokens <= station_tokens:
                token_matches.setdefault(stop_id, (stop_name, match_label))
    if token_matches:
        return _build_results(token_matches)

    # Tier 3: substring fallback on normalised full name (minimum length 3 to avoid noise).
    substring_matches: dict[str, tuple[str, str]] = {}
    for q_text, is_abbrev in query_variants:
        if len(q_text) < 3:
            continue
        match_label = "abbreviation" if is_abbrev else "partial"
        for stop_id, stop_name, full_norm, _, _ in indexed:
            if q_text in full_norm:
                substring_matches.setdefault(stop_id, (stop_name, match_label))
    if substring_matches:
        return _build_results(substring_matches)

    return []
