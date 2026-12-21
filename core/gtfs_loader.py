"""Load Namma Metro GTFS CSV files as plain Python structures."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

REQUIRED_GTFS_FILES: tuple[str, ...] = (
    "stops.txt",
    "routes.txt",
    "trips.txt",
    "stop_times.txt",
)

DEFAULT_GTFS_DIR: Path = Path(__file__).resolve().parent.parent / "data" / "gtfs"

GTFSRow = dict[str, str]


@dataclass(frozen=True)
class GTFSData:
    """In-memory representation of the core GTFS tables."""

    stops: list[GTFSRow]
    routes: list[GTFSRow]
    trips: list[GTFSRow]
    stop_times: list[GTFSRow]


def _read_csv(path: Path) -> list[GTFSRow]:
    if not path.is_file():
        raise FileNotFoundError(
            f"Missing required GTFS file: {path}. "
            "Run scripts/download_gtfs.py to fetch the feed."
        )

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError(f"GTFS file is empty or missing a header row: {path}")
        return [dict(row) for row in reader]


def load_gtfs(gtfs_dir: Path | str | None = None) -> GTFSData:
    """Load stops, routes, trips, and stop_times from a GTFS directory.

    Args:
        gtfs_dir: Path to the directory containing the GTFS .txt files.
            Defaults to `<repo_root>/data/gtfs`.

    Returns:
        GTFSData containing each table as a list of row dicts.

    Raises:
        FileNotFoundError: If the GTFS directory or any required file is missing.
        ValueError: If any required file has no header row.
    """
    target_dir = Path(gtfs_dir) if gtfs_dir is not None else DEFAULT_GTFS_DIR

    if not target_dir.is_dir():
        raise FileNotFoundError(
            f"GTFS directory not found: {target_dir}. "
            "Run scripts/download_gtfs.py to fetch the feed."
        )

    missing_files = [
        filename for filename in REQUIRED_GTFS_FILES if not (target_dir / filename).is_file()
    ]
    if missing_files:
        missing_list = ", ".join(missing_files)
        raise FileNotFoundError(
            f"Missing required GTFS file(s) in {target_dir}: {missing_list}. "
            "Run scripts/download_gtfs.py to fetch the feed."
        )

    return GTFSData(
        stops=_read_csv(target_dir / "stops.txt"),
        routes=_read_csv(target_dir / "routes.txt"),
        trips=_read_csv(target_dir / "trips.txt"),
        stop_times=_read_csv(target_dir / "stop_times.txt"),
    )
