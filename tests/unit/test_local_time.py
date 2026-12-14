"""Request times resolve to the right UTC instant across Madrid's DST changes, on any server zone.

Expected instants are written by hand from the brief and the design's DST table.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from aemet_antarctic.core.local_time import (
    AmbiguousLocalTimeError,
    EmptyRangeError,
    NonexistentLocalTimeError,
    TimeOutOfRangeError,
    TimeRange,
    to_madrid,
    to_utc,
)

SUMMER: timedelta = timedelta(hours=2)
WINTER: timedelta = timedelta(hours=1)


@pytest.fixture(autouse=True, params=["UTC", "Pacific/Auckland"])
def _every_server_zone(request: pytest.FixtureRequest, server_tz: Callable[[str], None]) -> None:
    server_tz(request.param)


def _at(text: str) -> datetime:
    """A datetime written as ISO 8601 text; naive unless the text has an offset."""
    return datetime.fromisoformat(text)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (_at("2026-07-01T14:00:00+02:00"), _at("2026-07-01T12:00:00Z")),
        (_at("2026-07-01T14:00:00Z"), _at("2026-07-01T14:00:00Z")),
        (_at("2026-07-01T14:00:00-05:00"), _at("2026-07-01T19:00:00Z")),
    ],
)
def test_explicit_offset_decides_the_instant(value: datetime, expected: datetime) -> None:
    result = to_utc(value)

    assert result == expected
    assert result.tzinfo is UTC


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (_at("2026-07-01T14:00:00"), _at("2026-07-01T12:00:00Z")),
        (_at("2026-01-15T09:00:00"), _at("2026-01-15T08:00:00Z")),
    ],
)
def test_naive_time_is_madrid_local(value: datetime, expected: datetime) -> None:
    result = to_utc(value)

    assert result == expected
    assert result.tzinfo is UTC


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (_at("2026-10-25T01:59:59"), _at("2026-10-24T23:59:59Z")),
        (_at("2026-10-25T03:00:00"), _at("2026-10-25T02:00:00Z")),
    ],
)
def test_times_around_the_repeated_autumn_hour_resolve(value: datetime, expected: datetime) -> None:
    assert to_utc(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        _at("2026-10-25T02:00:00"),
        _at("2026-10-25T02:30:00"),
        _at("2026-10-25T02:59:59"),
    ],
)
def test_repeated_autumn_hour_is_ambiguous(value: datetime) -> None:
    with pytest.raises(AmbiguousLocalTimeError) as raised:
        to_utc(value)

    assert raised.value.value == value
    assert raised.value.offsets == (SUMMER, WINTER)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (_at("2026-10-25T02:00:00+02:00"), _at("2026-10-25T00:00:00Z")),
        (_at("2026-10-25T02:00:00+01:00"), _at("2026-10-25T01:00:00Z")),
    ],
)
def test_offset_picks_either_repeated_hour(value: datetime, expected: datetime) -> None:
    result = to_utc(value)

    assert result == expected
    assert result.tzinfo is UTC


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (_at("2026-03-29T01:59:59"), _at("2026-03-29T00:59:59Z")),
        (_at("2026-03-29T03:00:00"), _at("2026-03-29T01:00:00Z")),
    ],
)
def test_times_around_the_spring_gap_resolve(value: datetime, expected: datetime) -> None:
    assert to_utc(value) == expected


@pytest.mark.parametrize("value", [_at("2026-03-29T02:00:00"), _at("2026-03-29T02:30:00")])
def test_spring_gap_is_nonexistent(value: datetime) -> None:
    with pytest.raises(NonexistentLocalTimeError) as raised:
        to_utc(value)

    assert raised.value.value == value


@pytest.mark.parametrize(
    "value",
    [
        _at("9999-12-31T23:59:59-01:00"),
        _at("0001-01-01T00:00:00+01:00"),
    ],
)
def test_conversion_overflow_is_an_input_error(value: datetime) -> None:
    with pytest.raises(TimeOutOfRangeError) as raised:
        to_utc(value)

    assert raised.value.value == value


@pytest.mark.parametrize(
    ("instant", "wall_clock", "offset"),
    [
        (_at("2026-10-25T00:00:00Z"), _at("2026-10-25T02:00:00"), SUMMER),
        (_at("2026-10-25T01:00:00Z"), _at("2026-10-25T02:00:00"), WINTER),
        (_at("2026-07-01T12:00:00Z"), _at("2026-07-01T14:00:00"), SUMMER),
    ],
)
def test_renders_in_madrid_with_offset(
    instant: datetime, wall_clock: datetime, offset: timedelta
) -> None:
    rendered = to_madrid(instant)

    assert rendered.replace(tzinfo=None) == wall_clock
    assert rendered.utcoffset() == offset


def test_rendering_a_naive_datetime_is_refused() -> None:
    with pytest.raises(ValueError, match="naive"):
        to_madrid(_at("2026-07-01T12:00:00"))


@pytest.mark.parametrize(
    ("start", "end", "expected_start", "expected_end"),
    [
        (
            _at("2026-10-25T01:00:00"),
            _at("2026-10-25T04:00:00"),
            _at("2026-10-24T23:00:00Z"),
            _at("2026-10-25T03:00:00Z"),
        ),
        (
            _at("2026-10-25T02:00:00+02:00"),
            _at("2026-10-25T02:00:00+01:00"),
            _at("2026-10-25T00:00:00Z"),
            _at("2026-10-25T01:00:00Z"),
        ),
    ],
)
def test_time_range_resolves_half_open_bounds(
    start: datetime, end: datetime, expected_start: datetime, expected_end: datetime
) -> None:
    resolved = TimeRange.resolve(start, end)

    assert (resolved.start, resolved.end) == (expected_start, expected_end)
    assert resolved.start.tzinfo is resolved.end.tzinfo is UTC


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (_at("2026-07-01T12:00:00"), _at("2026-07-01T12:00:00")),
        (_at("2026-07-01T12:00:00"), _at("2026-07-01T11:00:00")),
        (_at("2026-07-01T14:00:00"), _at("2026-07-01T12:00:00Z")),
    ],
)
def test_time_range_end_must_follow_start(start: datetime, end: datetime) -> None:
    with pytest.raises(EmptyRangeError):
        TimeRange.resolve(start, end)


def test_time_range_refuses_an_ambiguous_bound() -> None:
    with pytest.raises(AmbiguousLocalTimeError):
        TimeRange.resolve(_at("2026-10-25T01:00:00"), _at("2026-10-25T02:30:00"))
