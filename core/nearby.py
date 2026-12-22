"""Offline nearby-station lookup using GTFS parent stations and area centroids.

Distances are straight-line Haversine approximations in kilometres.
No station IDs or fares are hardcoded here.
"""

from __future__ import annotations

import csv
import difflib
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from core.gtfs_loader import load_gtfs

DEFAULT_AREAS_CSV: Path = (
    Path(__file__).resolve().parent.parent / "data" / "areas" / "bengaluru_areas.csv"
)

EARTH_RADIUS_KM = 6371.0
_STOP_WORDS = frozenset({"in", "at", "near", "around", "area", "Bengaluru", "bengaluru", "bangalore"})


@dataclass(frozen=True)
class NearbyStation:
    """A GTFS parent station ranked by approximate straight-line distance."""

    stop_id: str
    stop_name: str
    lat: float
    lon: float
    distance_km: float


@dataclass(frozen=True)
class AreaMatch:
    """A matched Bengaluru neighbourhood centroid from the offline CSV."""

    area: str
    lat: float
    lon: float


def _normalise(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    tokens = [tok for tok in cleaned.split() if tok not in {"in", "at", "near", "around", "bengaluru", "bangalore"}]
    return " ".join(tokens)


def validate_coords(lat: float, lon: float) -> tuple[float, float]:
    """Validate geographic coordinates and return floats."""
    lat_f = float(lat)
    lon_f = float(lon)
    if not (math.isfinite(lat_f) and -90.0 <= lat_f <= 90.0):
        raise ValueError(f"Latitude must be between -90 and 90, got {lat!r}.")
    if not (math.isfinite(lon_f) and -180.0 <= lon_f <= 180.0):
        raise ValueError(f"Longitude must be between -180 and 180, got {lon!r}.")
    return lat_f, lon_f


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute straight-line great-circle distance in kilometres."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


@lru_cache(maxsize=4)
def _parent_stations(gtfs_dir: str | None = None) -> tuple[tuple[str, str, float, float], ...]:
    gtfs = load_gtfs(gtfs_dir)
    stations: list[tuple[str, str, float, float]] = []
    for row in gtfs.stops:
        if row.get("location_type") != "1":
            continue
        stop_id = (row.get("stop_id") or "").strip()
        stop_name = (row.get("stop_name") or "").strip()
        lat_raw = (row.get("stop_lat") or "").strip()
        lon_raw = (row.get("stop_lon") or "").strip()
        if not stop_id or not stop_name or not lat_raw or not lon_raw:
            continue
        try:
            lat, lon = validate_coords(float(lat_raw), float(lon_raw))
        except ValueError:
            continue
        stations.append((stop_id, stop_name, lat, lon))
    return tuple(stations)


@lru_cache(maxsize=4)
def _load_areas(areas_csv: str | None = None) -> dict[str, AreaMatch]:
    path = Path(areas_csv) if areas_csv else DEFAULT_AREAS_CSV
    if not path.is_file():
        raise FileNotFoundError(f"Missing Bengaluru areas CSV: {path}")
    index: dict[str, AreaMatch] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            area = (row.get("area") or "").strip()
            if not area:
                continue
            lat, lon = validate_coords(float(row["lat"]), float(row["lon"]))
            match = AreaMatch(area=area, lat=lat, lon=lon)
            norm_area = _normalise(area)
            if norm_area:
                index[norm_area] = match
            aliases_raw = row.get("aliases") or ""
            for alias in aliases_raw.split("|"):
                norm_alias = _normalise(alias)
                if norm_alias:
                    index[norm_alias] = match
    return index


def nearest_stations(
    lat: float,
    lon: float,
    limit: int = 3,
    gtfs_dir: Path | str | None = None,
) -> list[NearbyStation]:
    """Return the closest GTFS parent stations to ``(lat, lon)``."""
    lat_f, lon_f = validate_coords(lat, lon)
    if limit < 1:
        raise ValueError(f"limit must be >= 1, got {limit!r}.")
    key = str(Path(gtfs_dir).resolve()) if gtfs_dir is not None else None
    ranked = [
        NearbyStation(
            stop_id=stop_id,
            stop_name=stop_name,
            lat=s_lat,
            lon=s_lon,
            distance_km=round(haversine_km(lat_f, lon_f, s_lat, s_lon), 2),
        )
        for stop_id, stop_name, s_lat, s_lon in _parent_stations(key)
    ]
    ranked.sort(key=lambda item: (item.distance_km, item.stop_name))
    return ranked[:limit]


def lookup_area(text: str, areas_csv: Path | str | None = None) -> AreaMatch | None:
    """Resolve a Bengaluru area name or alias from the offline CSV.

    Returns ``None`` if unknown (never guesses).
    """
    norm = _normalise(text)
    if not norm:
        return None
    key = str(Path(areas_csv).resolve()) if areas_csv is not None else None
    index = _load_areas(key)
    if norm in index:
        return index[norm]
    if len(norm) >= 5:
        matches = difflib.get_close_matches(norm, index.keys(), n=1, cutoff=0.82)
        if matches:
            return index[matches[0]]
    return None


def nearest_to_area(
    area_text: str,
    limit: int = 3,
    areas_csv: Path | str | None = None,
    gtfs_dir: Path | str | None = None,
) -> tuple[AreaMatch, list[NearbyStation]] | None:
    """Return the matched area and its nearest GTFS parent stations, or ``None``."""
    match = lookup_area(area_text, areas_csv=areas_csv)
    if match is None:
        return None
    return match, nearest_stations(match.lat, match.lon, limit=limit, gtfs_dir=gtfs_dir)
