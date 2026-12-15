"""Readings group into Madrid hours, days and months across DST, on any server time zone.

Expected labels, counts and boundaries are written by hand from the brief and the design's DST
table.
"""

import math
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from aemet_antarctic.core.aggregation import Bucket, Period, aggregate, madrid_months
from aemet_antarctic.core.local_time import TimeRange, to_madrid
from aemet_antarctic.core.observations import Field, Observation, StationId
from tests.helpers import at

pytestmark = pytest.mark.usefixtures("every_server_zone")

ALL_FIELDS: tuple[Field, ...] = (Field.TEMPERATURE, Field.PRESSURE, Field.WIND_SPEED)
TEN_MINUTES: timedelta = timedelta(minutes=10)


def _range(start: str, end: str) -> TimeRange:
    """A range from offset-carrying text, held as UTC instants as the type documents."""
    return TimeRange(at(start).astimezone(UTC), at(end).astimezone(UTC))


def _reading(
    when: str | datetime,
    temperature: float | None = 1.0,
    pressure: float | None = 990.0,
    wind_speed: float | None = 5.0,
) -> Observation:
    """A reading at `when` (text or aware datetime with any offset), stored as UTC."""
    observed_at = (at(when) if isinstance(when, str) else when).astimezone(UTC)
    return Observation(StationId.JUAN_CARLOS_I, observed_at, temperature, pressure, wind_speed)


def _every_ten_minutes(start: str, end: str) -> list[Observation]:
    first, last = at(start), at(end)
    count = (last - first) // TEN_MINUTES
    return [_reading(first + index * TEN_MINUTES) for index in range(count)]


def _labels(buckets: list[Bucket]) -> list[str]:
    return [to_madrid(bucket.start).isoformat() for bucket in buckets]


def test_hourly_autumn_day_has_two_0200_buckets() -> None:
    readings = _every_ten_minutes("2026-10-24T23:00:00Z", "2026-10-25T03:00:00Z")

    buckets = list(
        aggregate(
            readings,
            _range("2026-10-24T23:00:00Z", "2026-10-25T03:00:00Z"),
            Period.HOURLY,
            ALL_FIELDS,
        )
    )

    assert _labels(buckets) == [
        "2026-10-25T01:00:00+02:00",
        "2026-10-25T02:00:00+02:00",
        "2026-10-25T02:00:00+01:00",
        "2026-10-25T03:00:00+01:00",
    ]
    assert [bucket.expected for bucket in buckets] == [6, 6, 6, 6]
    assert [bucket.samples[Field.TEMPERATURE] for bucket in buckets] == [6, 6, 6, 6]


def test_range_starting_in_the_second_0200_hour_keeps_its_bucket() -> None:
    buckets = list(
        aggregate(
            [], _range("2026-10-25T01:20:00Z", "2026-10-25T02:00:00Z"), Period.HOURLY, ALL_FIELDS
        )
    )

    assert _labels(buckets) == ["2026-10-25T02:00:00+01:00"]
    assert buckets[0].expected == 4


def test_hourly_spring_day_has_no_0200_bucket() -> None:
    buckets = list(
        aggregate(
            [], _range("2026-03-29T00:00:00Z", "2026-03-29T02:00:00Z"), Period.HOURLY, ALL_FIELDS
        )
    )

    assert _labels(buckets) == ["2026-03-29T01:00:00+01:00", "2026-03-29T03:00:00+02:00"]


@pytest.mark.parametrize(
    ("start", "end", "label", "expected"),
    [
        ("2026-10-24T22:00:00Z", "2026-10-25T23:00:00Z", "2026-10-25T00:00:00+02:00", 150),
        ("2026-03-28T23:00:00Z", "2026-03-29T22:00:00Z", "2026-03-29T00:00:00+01:00", 138),
    ],
)
def test_daily_buckets_follow_local_midnight(
    start: str, end: str, label: str, expected: int
) -> None:
    buckets = list(aggregate([], _range(start, end), Period.DAILY, ALL_FIELDS))

    assert _labels(buckets) == [label]
    assert buckets[0].expected == expected


@pytest.mark.parametrize(
    ("start", "end", "label", "expected"),
    [
        ("2026-09-30T22:00:00Z", "2026-10-31T23:00:00Z", "2026-10-01T00:00:00+02:00", 4470),
        ("2026-02-28T23:00:00Z", "2026-03-31T22:00:00Z", "2026-03-01T00:00:00+01:00", 4458),
        ("2024-01-31T23:00:00Z", "2024-02-29T23:00:00Z", "2024-02-01T00:00:00+01:00", 4176),
        ("2025-11-30T23:00:00Z", "2025-12-31T23:00:00Z", "2025-12-01T00:00:00+01:00", 4464),
    ],
)
def test_monthly_buckets_follow_the_local_calendar(
    start: str, end: str, label: str, expected: int
) -> None:
    buckets = list(aggregate([], _range(start, end), Period.MONTHLY, ALL_FIELDS))

    assert _labels(buckets) == [label]
    assert buckets[0].expected == expected


def test_consecutive_daily_buckets_split_readings_at_local_midnight() -> None:
    readings = [
        _reading("2026-10-24T21:50:00Z", 1.0),  # 23:50 local on the 24th
        _reading("2026-10-24T22:00:00Z", 2.0),  # midnight starting the 25th
        _reading("2026-10-25T22:50:00Z", 2.0),  # 23:50 local on the 25th, after the extra hour
        _reading("2026-10-25T23:00:00Z", 3.0),  # midnight starting the 26th
    ]

    buckets = list(
        aggregate(
            readings,
            _range("2026-10-24T12:00:00Z", "2026-10-26T12:00:00Z"),
            Period.DAILY,
            ALL_FIELDS,
        )
    )

    assert _labels(buckets) == [
        "2026-10-24T00:00:00+02:00",
        "2026-10-25T00:00:00+02:00",
        "2026-10-26T00:00:00+01:00",
    ]
    assert [bucket.expected for bucket in buckets] == [60, 150, 78]
    assert [bucket.samples[Field.TEMPERATURE] for bucket in buckets] == [1, 2, 1]
    assert [bucket.means[Field.TEMPERATURE] for bucket in buckets] == [1.0, 2.0, 3.0]


def test_consecutive_monthly_buckets_split_readings_at_the_local_first() -> None:
    readings = [
        _reading("2025-12-31T22:50:00Z", 1.0),  # 23:50 local on 31 December
        _reading("2025-12-31T23:00:00Z", 2.0),  # midnight starting January
        _reading("2026-01-31T22:50:00Z", 2.0),  # 23:50 local on 31 January
        _reading("2026-01-31T23:00:00Z", 3.0),  # midnight starting February
        _reading("2026-02-28T22:50:00Z", 3.0),  # 23:50 local on 28 February
        _reading("2026-02-28T23:00:00Z", 4.0),  # midnight starting March
    ]

    buckets = list(
        aggregate(
            readings,
            _range("2025-12-15T12:00:00Z", "2026-03-01T12:00:00Z"),
            Period.MONTHLY,
            ALL_FIELDS,
        )
    )

    assert _labels(buckets) == [
        "2025-12-01T00:00:00+01:00",
        "2026-01-01T00:00:00+01:00",
        "2026-02-01T00:00:00+01:00",
        "2026-03-01T00:00:00+01:00",
    ]
    assert [bucket.expected for bucket in buckets] == [2370, 4464, 4032, 78]
    assert [bucket.samples[Field.TEMPERATURE] for bucket in buckets] == [1, 2, 2, 1]
    assert [bucket.means[Field.TEMPERATURE] for bucket in buckets] == [1.0, 2.0, 3.0, 4.0]


def test_partial_bucket_counts_only_the_requested_part() -> None:
    before = [
        _reading("2026-07-01T14:00:00+02:00", 100.0),
        _reading("2026-07-01T14:10:00+02:00", 100.0),
    ]
    inside = _every_ten_minutes("2026-07-01T14:20:00+02:00", "2026-07-01T15:00:00+02:00")
    after = [_reading("2026-07-01T15:00:00+02:00", 100.0)]

    buckets = list(
        aggregate(
            before + inside + after,
            _range("2026-07-01T14:20:00+02:00", "2026-07-01T15:00:00+02:00"),
            Period.HOURLY,
            ALL_FIELDS,
        )
    )

    assert _labels(buckets) == ["2026-07-01T14:00:00+02:00"]
    assert buckets[0].expected == 4
    assert buckets[0].samples[Field.TEMPERATURE] == 4
    assert buckets[0].means[Field.TEMPERATURE] == 1.0


def test_range_ending_inside_a_bucket_counts_only_up_to_the_end() -> None:
    readings = [
        _reading(f"2026-07-01T12:{minute:02d}:00Z", temperature)
        for minute, temperature in zip(
            range(0, 60, 10), [1.0, 2.0, 3.0, 100.0, 100.0, 100.0], strict=True
        )
    ]

    [bucket] = aggregate(
        readings, _range("2026-07-01T12:00:00Z", "2026-07-01T12:30:00Z"), Period.HOURLY, ALL_FIELDS
    )

    assert bucket.expected == 3
    assert bucket.samples[Field.TEMPERATURE] == 3
    assert bucket.means[Field.TEMPERATURE] == 2.0


def test_expected_counts_only_grid_slots_after_an_off_grid_start() -> None:
    buckets = list(
        aggregate(
            [], _range("2026-07-01T12:25:00Z", "2026-07-01T13:00:00Z"), Period.HOURLY, ALL_FIELDS
        )
    )

    assert [bucket.expected for bucket in buckets] == [3]


def test_mean_is_not_rounded() -> None:
    readings = [
        _reading(f"2026-07-01T12:{minute:02d}:00Z", temperature)
        for minute, temperature in zip(range(0, 60, 10), [0.0] * 5 + [0.1], strict=True)
    ]

    [bucket] = aggregate(
        readings, _range("2026-07-01T12:00:00Z", "2026-07-01T13:00:00Z"), Period.HOURLY, ALL_FIELDS
    )

    mean = bucket.means[Field.TEMPERATURE]
    assert mean is not None
    assert math.isclose(mean, 0.1 / 6, rel_tol=0, abs_tol=1e-12)


def test_mean_of_extreme_finite_values_does_not_overflow() -> None:
    readings = [_reading("2026-07-01T12:00:00Z", 1e308), _reading("2026-07-01T12:10:00Z", 1e308)]

    [bucket] = aggregate(
        readings, _range("2026-07-01T12:00:00Z", "2026-07-01T13:00:00Z"), Period.HOURLY, ALL_FIELDS
    )

    assert bucket.means[Field.TEMPERATURE] == 1e308


def _hourly_temperature_mean(temperatures: list[float]) -> float | None:
    readings = [
        _reading(f"2026-07-01T12:{index * 10:02d}:00Z", temperature)
        for index, temperature in enumerate(temperatures)
    ]
    [bucket] = aggregate(
        readings, _range("2026-07-01T12:00:00Z", "2026-07-01T13:00:00Z"), Period.HOURLY, ALL_FIELDS
    )
    return bucket.means[Field.TEMPERATURE]


def test_mean_of_three_largest_floats_is_the_largest_float() -> None:
    assert _hourly_temperature_mean([sys.float_info.max] * 3) == sys.float_info.max


def test_mean_keeps_cancellation_between_large_values() -> None:
    mean = _hourly_temperature_mean([1e17, -99999999999999984.0, 0.0])

    assert mean is not None
    assert math.isclose(mean, 16 / 3, rel_tol=0, abs_tol=1e-12)


def test_fields_are_averaged_independently() -> None:
    readings = [
        _reading("2026-07-01T12:00:00Z", 1.0, None, None),
        _reading("2026-07-01T12:10:00Z", 2.0, 1000.0, None),
        _reading("2026-07-01T12:20:00Z", None, None, None),
        _reading("2026-07-01T12:30:00Z", 3.0, 1001.0, None),
        _reading("2026-07-01T12:40:00Z", 4.0, 1002.0, None),
        _reading("2026-07-01T12:50:00Z", 5.0, 1003.0, None),
    ]

    [bucket] = aggregate(
        readings, _range("2026-07-01T12:00:00Z", "2026-07-01T13:00:00Z"), Period.HOURLY, ALL_FIELDS
    )

    assert bucket.samples == {Field.TEMPERATURE: 5, Field.PRESSURE: 4, Field.WIND_SPEED: 0}
    assert bucket.means[Field.WIND_SPEED] is None
    temperature, pressure = bucket.means[Field.TEMPERATURE], bucket.means[Field.PRESSURE]
    assert temperature is not None
    assert pressure is not None
    assert math.isclose(temperature, 3.0)
    assert math.isclose(pressure, 1001.5)
    assert bucket.expected == 6


def test_equal_timestamps_are_not_out_of_order() -> None:
    readings = [_reading("2026-07-01T12:00:00Z", 1.0), _reading("2026-07-01T12:00:00Z", 3.0)]

    [bucket] = aggregate(
        readings, _range("2026-07-01T12:00:00Z", "2026-07-01T13:00:00Z"), Period.HOURLY, ALL_FIELDS
    )

    assert bucket.samples[Field.TEMPERATURE] == 2


def test_empty_bucket_is_null_and_unselected_fields_are_absent() -> None:
    readings = _every_ten_minutes("2026-07-01T12:00:00Z", "2026-07-01T13:00:00Z")
    time_range = _range("2026-07-01T12:00:00Z", "2026-07-01T14:00:00Z")

    first, second = aggregate(readings, time_range, Period.HOURLY, ALL_FIELDS)
    [only_temperature, _] = aggregate(readings, time_range, Period.HOURLY, (Field.TEMPERATURE,))

    assert first.samples[Field.TEMPERATURE] == 6
    assert second.means == {Field.TEMPERATURE: None, Field.PRESSURE: None, Field.WIND_SPEED: None}
    assert second.samples == {Field.TEMPERATURE: 0, Field.PRESSURE: 0, Field.WIND_SPEED: 0}
    assert second.expected == 6
    assert list(only_temperature.means) == [Field.TEMPERATURE]
    assert list(only_temperature.samples) == [Field.TEMPERATURE]


def test_reads_lazily_and_refuses_unordered_input() -> None:
    readings = _every_ten_minutes("2026-07-01T12:00:00Z", "2026-07-01T14:00:00Z")
    read: list[Observation] = []

    def recording() -> Iterator[Observation]:
        for reading in readings:
            read.append(reading)
            yield reading

    time_range = _range("2026-07-01T12:00:00Z", "2026-07-01T14:00:00Z")
    first = next(aggregate(recording(), time_range, Period.HOURLY, ALL_FIELDS))
    unordered = [_reading("2026-07-01T12:10:00Z"), _reading("2026-07-01T12:00:00Z")]

    assert first.samples[Field.TEMPERATURE] == 6
    assert read[-1].observed_at == at("2026-07-01T13:00:00Z")
    with pytest.raises(ValueError, match="order"):
        list(aggregate(unordered, time_range, Period.HOURLY, ALL_FIELDS))


def test_madrid_months_cut_at_local_month_starts() -> None:
    within_october = _range("2026-10-24T23:00:00Z", "2026-10-25T03:00:00Z")

    pieces = madrid_months(_range("2026-02-15T00:00:00+01:00", "2026-04-15T00:00:00+02:00"))

    assert pieces == (
        _range("2026-02-14T23:00:00Z", "2026-02-28T23:00:00Z"),
        _range("2026-02-28T23:00:00Z", "2026-03-31T22:00:00Z"),
        _range("2026-03-31T22:00:00Z", "2026-04-14T22:00:00Z"),
    )
    assert madrid_months(within_october) == (within_october,)
