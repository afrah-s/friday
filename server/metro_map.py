"""Offline station and line geometry for the console map, derived from GTFS."""

from functools import lru_cache

from core.gtfs_loader import load_gtfs
from core.routes import _load_graph


@lru_cache(maxsize=1)
def map_data() -> dict:
    feed = load_gtfs()
    graph = _load_graph()
    stations = {}
    for stop in feed.stops:
        if stop.get("location_type") != "1":
            continue
        try:
            lat, lon = float(stop["stop_lat"]), float(stop["stop_lon"])
        except (KeyError, ValueError, TypeError):
            continue
        stations[stop["stop_id"]] = {"id": stop["stop_id"], "name": stop["stop_name"],
                                     "lat": lat, "lon": lon}
    edges = set()
    for origin, neighbors in graph.adjacency.items():
        for destination, route in neighbors:
            if origin in stations and destination in stations and origin != destination:
                a, b = sorted((origin, destination))
                edges.add((a, b, route))
    return {
        "stations": list(stations.values()),
        "edges": [{"from": a, "to": b, "line": graph.line_names.get(route, route)}
                  for a, b, route in sorted(edges)],
    }
