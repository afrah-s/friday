"""BMRCL chart lookup and unrounded discount calculation.

Discount rules follow the project spec and remain unverified against official text.
"""

import csv
from dataclasses import dataclass
from datetime import date, time
from decimal import Decimal
from pathlib import Path

FARE_FILE = Path(__file__).resolve().parents[1] / "data/fares/bmrcl_2025-02-14.csv"
FARE_DATE = date.fromisoformat(FARE_FILE.stem.removeprefix("bmrcl_"))
HOLIDAYS = {(1, 26), (8, 15), (10, 2)}


def _load_fares() -> dict[str, int]:
    try:
        with FARE_FILE.open(encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            if not {"stations_travelled", "fare_rs"}.issubset(reader.fieldnames or []):
                raise ValueError(f"Missing fare columns in {FARE_FILE}")
            fares = {}
            for row in reader:
                key = row["stations_travelled"]
                if key in fares:
                    raise ValueError(f"Duplicate fare row {key!r} in {FARE_FILE}")
                try:
                    fare = int(row["fare_rs"])
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Invalid fare for {key!r} in {FARE_FILE}") from exc
                if fare < 0:
                    raise ValueError(f"Negative fare for {key!r} in {FARE_FILE}")
                fares[key] = fare
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Fare CSV not found: {FARE_FILE}") from exc
    required = {str(n) for n in range(1, 31)} | {
        "greater_than_30", "same_station_entry_exit"
    }
    missing = required - fares.keys()
    if missing:
        raise ValueError(f"Missing fare rows in {FARE_FILE}: {', '.join(sorted(missing))}")
    return fares


def get_fare(stations_travelled: int, same_station: bool = False) -> int:
    """Return the base fare in rupees from the chart."""
    if type(stations_travelled) is not int or stations_travelled < 0:
        raise ValueError("stations_travelled must be a non-negative integer")
    if type(same_station) is not bool:
        raise ValueError("same_station must be a boolean")
    if not same_station and stations_travelled == 0:
        raise ValueError("Zero stations requires same_station=True")
    key = (
        "same_station_entry_exit" if same_station else
        "greater_than_30" if stations_travelled > 30 else str(stations_travelled)
    )
    return _load_fares()[key]


@dataclass(frozen=True)
class DiscountResult:
    base_fare: Decimal
    discount_amount: Decimal
    final_fare: Decimal
    source_file: str
    source_date: date

    @property
    def display_fare(self) -> str:
        """Format for display without changing the exact stored fare."""
        return format(self.final_fare, ".2f")


def get_time_band(clock_time: time | str) -> str:
    """Classify a local clock time using the specified half-open intervals."""
    if isinstance(clock_time, str):
        try:
            clock_time = time.fromisoformat(clock_time)
        except ValueError as exc:
            raise ValueError("clock_time must be a valid ISO time") from exc
    if not isinstance(clock_time, time):
        raise ValueError("clock_time must be a time or ISO time string")
    local_time = clock_time.replace(tzinfo=None)
    if local_time < time(8) or time(12) <= local_time < time(16) or local_time >= time(21):
        return "non_peak"
    return "peak"


def calculate_discount(
    base_fare: int | Decimal,
    time_band: str,
    card_type: str,
    *,
    travel_date: date | None = None,
    day_type: str | None = None,
) -> DiscountResult:
    """Apply the specified discount without rounding.

    Supply day_type as weekday, sunday or holiday. If supplied, travel_date
    must match it. Fixed holidays take precedence when they fall on Sunday.
    """
    if time_band not in {"peak", "non_peak"}:
        raise ValueError("time_band must be peak or non_peak")
    if card_type not in {"smart_card", "ncmc", "cash"}:
        raise ValueError("card_type must be smart_card, ncmc or cash")
    if type(base_fare) not in (int, Decimal):
        raise ValueError("base_fare must be an integer or Decimal")
    base = Decimal(base_fare)
    if not base.is_finite() or base < 0:
        raise ValueError("base_fare must be finite and non-negative")
    if base not in _load_fares().values():
        raise ValueError("base_fare must come from the fare CSV")
    if day_type is None:
        raise ValueError("day_type is required")
    if day_type not in {"weekday", "sunday", "holiday"}:
        raise ValueError("day_type must be weekday, sunday or holiday")
    if travel_date is not None and type(travel_date) is not date:
        raise ValueError("travel_date must be a date")
    if travel_date is not None:
        if (travel_date.month, travel_date.day) in HOLIDAYS:
            actual_day_type = "holiday"
        elif travel_date.weekday() == 6:
            actual_day_type = "sunday"
        else:
            actual_day_type = "weekday"
        if day_type != actual_day_type:
            raise ValueError(
                f"day_type {day_type!r} conflicts with travel_date {travel_date} "
                f"(expected {actual_day_type!r})"
            )
    holiday = day_type in {"sunday", "holiday"}
    # Open item: whether same-station entry/exit is eligible for discounts.
    # A base fare alone cannot distinguish it from a one-station journey.
    rate = Decimal("0") if card_type == "cash" else (
        Decimal("0.10") if holiday or time_band == "non_peak" else Decimal("0.05")
    )
    discount = base * rate
    return DiscountResult(base, discount, base - discount, FARE_FILE.name, FARE_DATE)
