"""Independent expectations for the BMRCL chart dated 14.02.2025."""

from datetime import date, time
from decimal import Decimal

import pytest

from core import fares


EXPECTED_FARES = {
    1: 10, 2: 10, 3: 20, 4: 20, 5: 30, 6: 30,
    7: 40, 8: 40, 9: 50, 10: 50, 11: 60, 12: 60,
    13: 60, 14: 60, 15: 60, 16: 70, 17: 70, 18: 70,
    19: 70, 20: 70, 21: 80, 22: 80, 23: 80, 24: 80,
    25: 80, 26: 90, 27: 90, 28: 90, 29: 90, 30: 90,
    "greater_than_30": 90, "same_station": 10,
}


@pytest.mark.parametrize("key,expected", EXPECTED_FARES.items())
def test_chart_row(key, expected):
    if key == "same_station":
        actual = fares.get_fare(0, same_station=True)
    elif key == "greater_than_30":
        actual = fares.get_fare(31)
    else:
        actual = fares.get_fare(key)
    assert actual == expected


@pytest.mark.parametrize("clock,expected", [
    ("07:59", "non_peak"), ("08:00", "peak"),
    ("11:59", "peak"), ("12:00", "non_peak"),
    ("15:59", "non_peak"), ("16:00", "peak"),
    ("20:59", "peak"), ("21:00", "non_peak"),
])
def test_time_band(clock, expected):
    assert fares.get_time_band(clock) == expected
    assert fares.get_time_band(time.fromisoformat(clock)) == expected


@pytest.mark.parametrize("card", ["smart_card", "ncmc"])
@pytest.mark.parametrize("day", [date(2026, 12, 21), date(2026, 12, 26)])
@pytest.mark.parametrize("band,rate", [("peak", "0.05"), ("non_peak", "0.10")])
def test_regular_discount(card, day, band, rate):
    result = fares.calculate_discount(
        EXPECTED_FARES[14], band, card, day_type="weekday", travel_date=day
    )
    assert result.discount_amount == Decimal(EXPECTED_FARES[14]) * Decimal(rate)
    assert result.final_fare == result.base_fare - result.discount_amount
    assert result.source_file == "bmrcl_2025-02-14.csv"
    assert result.source_date == date(2025, 2, 14)


@pytest.mark.parametrize("card", ["smart_card", "ncmc"])
@pytest.mark.parametrize("day", [
    date(2026, 1, 26), date(2026, 8, 15), date(2026, 10, 2),
])
@pytest.mark.parametrize("band", ["peak", "non_peak"])
def test_holiday_discount(card, day, band):
    result = fares.calculate_discount(
        EXPECTED_FARES[14], band, card, day_type="holiday", travel_date=day
    )
    assert result.discount_amount == Decimal(EXPECTED_FARES[14]) * Decimal("0.10")


@pytest.mark.parametrize("card", ["smart_card", "ncmc"])
def test_sunday_at_1800(card):
    band = fares.get_time_band("18:00")
    assert band == "peak"
    result = fares.calculate_discount(
        EXPECTED_FARES[14], band, card, day_type="sunday", travel_date=date(2026, 12, 20)
    )
    assert result.discount_amount == Decimal(EXPECTED_FARES[14]) * Decimal("0.10")


@pytest.mark.parametrize("day_type", ["weekday", "sunday", "holiday"])
@pytest.mark.parametrize("band", ["peak", "non_peak"])
def test_cash(day_type, band):
    result = fares.calculate_discount(EXPECTED_FARES[14], band, "cash", day_type=day_type)
    assert result.discount_amount == Decimal("0")
    assert result.final_fare == result.base_fare


@pytest.mark.parametrize("day_type,rate", [
    ("weekday", "0.05"), ("sunday", "0.10"), ("holiday", "0.10"),
])
def test_day_type(day_type, rate):
    result = fares.calculate_discount(EXPECTED_FARES[1], "peak", "smart_card", day_type=day_type)
    assert result.discount_amount == Decimal(EXPECTED_FARES[1]) * Decimal(rate)


def test_fractional_fare_and_display():
    result = fares.calculate_discount(EXPECTED_FARES[1], "peak", "smart_card", day_type="weekday")
    assert result.discount_amount == Decimal("0.5")
    assert result.final_fare == Decimal("9.5")
    assert isinstance(result.final_fare, Decimal)
    assert result.display_fare == "9.50"


# Open item pending BMRCL confirmation of same-station discount eligibility.
@pytest.mark.xfail(strict=True, reason="Open item: same-station discount eligibility needs BMRCL confirmation")
def test_same_station_discount_eligibility():
    base = fares.get_fare(0, same_station=True)
    result = fares.calculate_discount(base, "peak", "smart_card", day_type="weekday")
    assert result.discount_amount == Decimal("0")


@pytest.mark.parametrize("stations", [-1, 0, 1.5, True])
def test_invalid_station_count(stations):
    with pytest.raises(ValueError):
        fares.get_fare(stations)


@pytest.mark.parametrize("band,card", [("unknown", "cash"), ("peak", "standard")])
def test_invalid_discount_inputs(band, card):
    with pytest.raises(ValueError):
        fares.calculate_discount(EXPECTED_FARES[1], band, card, day_type="weekday")


def test_day_required():
    with pytest.raises(ValueError, match="day_type is required"):
        fares.calculate_discount(EXPECTED_FARES[1], "peak", "cash")


def test_invalid_day_type():
    with pytest.raises(ValueError, match="day_type must"):
        fares.calculate_discount(EXPECTED_FARES[1], "peak", "cash", day_type="unknown")


def test_date_does_not_replace_day_type():
    with pytest.raises(ValueError, match="day_type is required"):
        fares.calculate_discount(
            EXPECTED_FARES[1], "peak", "cash", travel_date=date(2026, 12, 21)
        )


@pytest.mark.parametrize("day_type,day", [
    ("weekday", date(2026, 12, 20)),  # Sunday
    ("weekday", date(2026, 1, 26)),
    ("weekday", date(2026, 8, 15)),
    ("weekday", date(2026, 10, 2)),
    ("sunday", date(2026, 12, 21)),
    ("holiday", date(2026, 12, 21)),
    ("holiday", date(2026, 12, 20)),
    ("sunday", date(2026, 8, 15)),
])
def test_conflicting_day_type_and_date(day_type, day):
    with pytest.raises(ValueError, match="day_type .* conflicts with travel_date"):
        fares.calculate_discount(
            EXPECTED_FARES[1], "peak", "smart_card", day_type=day_type, travel_date=day
        )


@pytest.mark.parametrize("day_type,day", [
    ("weekday", date(2026, 12, 21)),
    ("sunday", date(2026, 12, 20)),
    ("holiday", date(2026, 1, 26)),
])
def test_matching_day_type_and_date(day_type, day):
    result = fares.calculate_discount(
        EXPECTED_FARES[1], "peak", "smart_card", day_type=day_type, travel_date=day
    )
    rate = Decimal("0.05") if day_type == "weekday" else Decimal("0.10")
    assert result.discount_amount == result.base_fare * rate


def test_missing_csv(monkeypatch, tmp_path):
    monkeypatch.setattr(fares, "FARE_FILE", tmp_path / "missing.csv")
    with pytest.raises(FileNotFoundError, match="Fare CSV not found"):
        fares.get_fare(1)


def test_missing_row(monkeypatch, tmp_path):
    path = tmp_path / "incomplete.csv"
    path.write_text("stations_travelled,fare_rs\n", encoding="utf-8")
    monkeypatch.setattr(fares, "FARE_FILE", path)
    with pytest.raises(ValueError, match="Missing fare rows"):
        fares.get_fare(1)


def test_discount_rejects_fare_not_in_chart():
    with pytest.raises(ValueError, match="come from the fare CSV"):
        fares.calculate_discount(max(EXPECTED_FARES.values()) + 1, "peak", "ncmc", day_type="weekday")
