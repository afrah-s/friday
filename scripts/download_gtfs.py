"""Download and extract the Vonter/bmrcl-gtfs feed into data/gtfs/."""

from __future__ import annotations

import io
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

GTFS_ZIP_URL = "https://raw.githubusercontent.com/Vonter/bmrcl-gtfs/main/gtfs/bmrcl.zip"
REQUIRED_FILES: tuple[str, ...] = (
    "stops.txt",
    "routes.txt",
    "trips.txt",
    "stop_times.txt",
)
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent.parent / "data" / "gtfs"


def _relative_member_path(info: zipfile.ZipInfo, strip_prefix: str | None) -> Path | None:
    posix = PurePosixPath(info.filename)
    if posix.is_absolute() or ".." in posix.parts:
        raise ValueError(f"Unsafe path in GTFS archive: {info.filename}")

    parts = posix.parts
    if strip_prefix is not None:
        if not parts or parts[0] != strip_prefix:
            raise ValueError(f"Unexpected member outside prefix '{strip_prefix}': {info.filename}")
        parts = parts[1:]

    if not parts or info.is_dir():
        return None
    return Path(*parts)


def _detect_common_prefix(infos: list[zipfile.ZipInfo]) -> str | None:
    file_parts = [
        PurePosixPath(info.filename).parts
        for info in infos
        if not info.is_dir() and info.filename.strip()
    ]
    if not file_parts:
        return None

    has_root_stops = any(len(parts) == 1 and parts[0] == "stops.txt" for parts in file_parts)
    if has_root_stops:
        return None

    first_segments = {parts[0] for parts in file_parts if len(parts) > 1}
    if len(first_segments) == 1 and all(len(parts) > 1 for parts in file_parts):
        return next(iter(first_segments))
    return None


def download_gtfs(output_dir: Path = DEFAULT_OUTPUT_DIR, url: str = GTFS_ZIP_URL) -> Path:
    """Fetch the BMRCL GTFS zip archive and extract it into output_dir."""
    print(f"Downloading GTFS feed from {url} ...")
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            archive_bytes = response.read()
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to download GTFS feed from {url}: {exc}") from exc

    output_dir.mkdir(parents=True, exist_ok=True)
    resolved_output = output_dir.resolve()

    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        infos = archive.infolist()
        strip_prefix = _detect_common_prefix(infos)

        for info in infos:
            rel_path = _relative_member_path(info, strip_prefix)
            if rel_path is None:
                continue

            dest_path = (resolved_output / rel_path).resolve()
            if resolved_output not in dest_path.parents:
                raise ValueError(f"Archive member escapes target directory: {info.filename}")

            dest_path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info, "r") as src, dest_path.open("wb") as dst:
                dst.write(src.read())

    missing = [name for name in REQUIRED_FILES if not (output_dir / name).is_file()]
    if missing:
        raise RuntimeError(
            f"Extracted archive in {output_dir} is missing required file(s): {', '.join(missing)}"
        )

    files = sorted(p for p in output_dir.rglob("*") if p.is_file())
    total_bytes = sum(p.stat().st_size for p in files)
    print(f"Extracted {len(files)} file(s) to {output_dir} ({total_bytes:,} bytes total):")
    for path in files:
        rel = path.relative_to(output_dir)
        print(f"  - {rel} ({path.stat().st_size:,} bytes)")

    return output_dir


if __name__ == "__main__":
    try:
        download_gtfs()
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
