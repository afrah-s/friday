"""Offline station and curved line geometry for the console map, derived from GTFS."""

from __future__ import annotations

import csv
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from core.gtfs_loader import DEFAULT_GTFS_DIR, load_gtfs
from core.routes import _load_graph


def _load_shapes(gtfs_dir: Path) -> dict[str, list[tuple[float, float]]]:
    path = gtfs_dir / "shapes.txt"
    if not path.is_file():
        return {}
    buckets: dict[str, list[tuple[int, float, float]]] = defaultdict(list)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            shape_id = (row.get("shape_id") or "").strip()
            if not shape_id:
                continue
            try:
                seq = int(row["shape_pt_sequence"])
                lat = float(row["shape_pt_lat"])
                lon = float(row["shape_pt_lon"])
            except (KeyError, ValueError, TypeError):
                continue
            buckets[shape_id].append((seq, lat, lon))
    shapes: dict[str, list[tuple[float, float]]] = {}
    for shape_id, pts in buckets.items():
        pts.sort(key=lambda item: item[0])
        shapes[shape_id] = [(round(lat, 5), round(lon, 5)) for _, lat, lon in pts]
    return shapes


def _nearest_shape_index(
    pts: list[tuple[float, float]], lat: float, lon: float, start_idx: int
) -> int:
    best_i = start_idx
    best_d = float("inf")
    for i in range(start_idx, len(pts)):
        d = (pts[i][0] - lat) ** 2 + (pts[i][1] - lon) ** 2
        if d < best_d:
            best_d = d
            best_i = i
    return best_i


def _build_edge_paths(
    feed, stations: dict[str, dict], gtfs_dir: Path
) -> dict[tuple[str, str, str], list[list[float]]]:
    shapes = _load_shapes(gtfs_dir)
    if not shapes:
        return {}

    parent_of: dict[str, str] = {}
    for stop in feed.stops:
        sid = (stop.get("stop_id") or "").strip()
        if stop.get("location_type") == "1":
            parent_of[sid] = sid
        elif (stop.get("parent_station") or "").strip():
            parent_of[sid] = stop["parent_station"].strip()

    trip_stop_seqs: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for row in feed.stop_times:
        tid = (row.get("trip_id") or "").strip()
        sid = parent_of.get((row.get("stop_id") or "").strip(), "")
        if not tid or sid not in stations:
            continue
        try:
            seq = int(row["stop_sequence"])
        except (KeyError, ValueError, TypeError):
            continue
        trip_stop_seqs[tid].append((seq, sid))

    edge_paths: dict[tuple[str, str, str], list[list[float]]] = {}
    seen_route_dir: set[tuple[str, str]] = set()
    for trip in feed.trips:
        route_id = (trip.get("route_id") or "").strip()
        direction = (trip.get("direction_id") or "").strip()
        shape_id = (trip.get("shape_id") or "").strip()
        trip_id = (trip.get("trip_id") or "").strip()
        if not shape_id or shape_id not in shapes or (route_id, direction) in seen_route_dir:
            continue
        stops_seq = trip_stop_seqs.get(trip_id)
        if not stops_seq:
            continue
        stops_seq.sort(key=lambda item: item[0])
        seen_route_dir.add((route_id, direction))

        pts = shapes[shape_id]
        stop_indices: list[tuple[str, int]] = []
        cursor = 0
        for _, sid in stops_seq:
            st = stations[sid]
            idx = _nearest_shape_index(pts, st["lat"], st["lon"], cursor)
            stop_indices.append((sid, idx))
            cursor = idx

        for (u, i1), (v, i2) in zip(stop_indices, stop_indices[1:]):
            if u == v or i2 < i1:
                continue
            a, b = sorted((u, v))
            key = (a, b, route_id)
            if key in edge_paths:
                continue
            sliced = pts[i1 + 1 : i2]
            # Guarantee exact station endpoints without overshooting back at platforms.
            ua, ub = stations[u], stations[v]
            full = [(round(ua["lat"], 5), round(ua["lon"], 5)), *sliced, (round(ub["lat"], 5), round(ub["lon"], 5))]
            # Deduplicate consecutive identical points.
            dedup: list[list[float]] = []
            for lat, lon in full:
                if not dedup or dedup[-1] != [lat, lon]:
                    dedup.append([lat, lon])
            if (u, v) != (a, b):
                dedup.reverse()
            edge_paths[key] = dedup
    return edge_paths


@lru_cache(maxsize=1)
def map_data() -> dict:
    feed = load_gtfs()
    graph = _load_graph()
    stations: dict[str, dict] = {}
    for stop in feed.stops:
        if stop.get("location_type") != "1":
            continue
        try:
            lat, lon = float(stop["stop_lat"]), float(stop["stop_lon"])
        except (KeyError, ValueError, TypeError):
            continue
        stations[stop["stop_id"]] = {
            "id": stop["stop_id"],
            "name": stop["stop_name"],
            "lat": lat,
            "lon": lon,
        }
    edges = set()
    for origin, neighbors in graph.adjacency.items():
        for destination, route in neighbors:
            if origin in stations and destination in stations and origin != destination:
                a, b = sorted((origin, destination))
                edges.add((a, b, route))
    edge_paths = _build_edge_paths(feed, stations, DEFAULT_GTFS_DIR)
    return {
        "stations": list(stations.values()),
        "edges": [
            {
                "from": a,
                "to": b,
                "line": graph.line_names.get(route, route),
                "path": edge_paths.get(
                    (a, b, route),
                    [
                        [stations[a]["lat"], stations[a]["lon"]],
                        [stations[b]["lat"], stations[b]["lon"]],
                    ],
                ),
            }
            for a, b, route in sorted(edges)
        ],
    }
