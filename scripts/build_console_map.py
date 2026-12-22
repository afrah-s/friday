"""Regenerate the offline map snapshot after updating the local GTFS feed."""

import json
from pathlib import Path

from server.metro_map import map_data

if __name__ == "__main__":
    target = Path(__file__).resolve().parents[1] / "web" / "metro-network.json"
    target.write_text(json.dumps(map_data(), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Saved {target}")
