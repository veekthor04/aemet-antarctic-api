"""Supported bounds and acquisition coverage, checked per UTC month.

Expected instants are written by hand.
"""

from datetime import date, datetime, timedelta

import pytest

from aemet_antarctic.core.coverage import (
    MissingWindow,
    UnsupportedRangeError,
    check_supported,
    missing_windows,
)
from aemet_antarctic.core.local_time import TimeRange
from aemet_antarctic.core.observations import StationId
from tests.helpers import at

JCI = StationId.JUAN_CARLOS_I
GDC = StationId.GABRIEL_DE_CASTILLA
HISTORY_START = date(2025, 1, 1)
NOW = at("2026-12-14T12:00:00Z")
LIMIT = timedelta(days=31)
SEPTEMBER = at("2025-09-01T00:00:00Z")
OCTOBER = at("2025-10-01T00:00:00Z")
NOVEMBER = at("2025-11-01T00:00:00Z")


def utc_range(start: str, end: str) -> TimeRange:
    return TimeRange(at(start), at(end))


def check(time_range: TimeRange) -> None:
    check_supported(time_range, history_start=HISTORY_START, now=NOW, limit=LIMIT)


@pytest.mark.parametrize(
    "time_range",
    [
        utc_range("2024-12-31T23:00:00Z", "2025-01-31T23:00:00Z"),  # Madrid's whole first January
        utc_range("2026-12-14T11:00:00Z", "2026-12-14T12:00:00Z"),  # ends exactly at now
    ],
    ids=["first Madrid month", "ends at now"],
)
def test_range_inside_the_bounds_passes(time_range: TimeRange) -> None:
    check(time_range)


@pytest.mark.parametrize(
    ("time_range", "reason"),
    [
        (utc_range("2024-12-31T22:59:59Z", "2025-01-01T01:00:00Z"), "before"),
        (utc_range("2026-12-14T11:00:00Z", "2026-12-14T12:00:01Z"), "after"),
        (utc_range("2025-03-01T00:00:00Z", "2025-04-01T01:00:01Z"), "31 days"),
    ],
    ids=["before history", "after now", "over the limit"],
)
def test_range_outside_the_bounds_is_refused(time_range: TimeRange, reason: str) -> None:
    with pytest.raises(UnsupportedRangeError, match=reason) as refused:
        check(time_range)

    assert (refused.value.start, refused.value.end) == (at("2024-12-31T23:00:00Z"), NOW)


@pytest.mark.parametrize(
    ("days", "longest"),
    [
        (31, utc_range("2025-03-01T00:00:00Z", "2025-04-01T01:00:00Z")),
        (366, utc_range("2025-03-01T00:00:00Z", "2026-03-02T01:00:00Z")),
        (3653, utc_range("2015-03-01T00:00:00Z", "2025-03-01T01:00:00Z")),
    ],
)
def test_a_limit_allows_one_extra_hour_and_no_more(days: int, longest: TimeRange) -> None:
    limit = timedelta(days=days)
    second_longer = TimeRange(longest.start, longest.end + timedelta(seconds=1))

    check_supported(longest, history_start=date(2005, 1, 1), now=NOW, limit=limit)
    with pytest.raises(UnsupportedRangeError, match=f"longer than {days} days"):
        check_supported(second_longer, history_start=date(2005, 1, 1), now=NOW, limit=limit)


def test_missing_windows_per_utc_month() -> None:
    time_range = utc_range("2025-09-30T22:00:00Z", "2025-10-01T02:00:00Z")

    missing = missing_windows(time_range, {JCI: {OCTOBER: NOVEMBER}, GDC: {}})

    assert missing == (
        MissingWindow(JCI, at("2025-09-30T22:00:00Z"), at("2025-10-01T00:00:00Z")),
        MissingWindow(GDC, at("2025-09-30T22:00:00Z"), at("2025-10-01T00:00:00Z")),
        MissingWindow(GDC, at("2025-10-01T00:00:00Z"), at("2025-10-01T02:00:00Z")),
    )


def test_both_months_checked_leaves_nothing_missing() -> None:
    time_range = utc_range("2025-09-30T22:00:00Z", "2025-10-01T02:00:00Z")

    assert missing_windows(time_range, {JCI: {SEPTEMBER: OCTOBER, OCTOBER: NOVEMBER}}) == ()


@pytest.mark.parametrize(
    ("checked_until", "expected"),
    [
        (at("2025-10-26T12:00:00Z"), (at("2025-10-26T12:00:00Z"), at("2025-10-26T14:00:00Z"))),
        (at("2025-10-26T00:00:00Z"), (at("2025-10-26T00:00:00Z"), at("2025-10-26T14:00:00Z"))),
        (at("2025-10-26T14:00:00Z"), None),
        (at("2025-10-26T18:00:00Z"), None),
    ],
    ids=["tail open", "checked up to the start", "checked up to the end", "checked past the end"],
)
def test_open_month_is_covered_only_up_to_checked_until(
    checked_until: datetime, expected: tuple[datetime, datetime] | None
) -> None:
    time_range = utc_range("2025-10-26T00:00:00Z", "2025-10-26T14:00:00Z")

    missing = missing_windows(time_range, {JCI: {OCTOBER: checked_until}})

    assert missing == (() if expected is None else (MissingWindow(JCI, *expected),))


def test_a_row_for_another_month_covers_nothing() -> None:
    time_range = utc_range("2025-10-26T00:00:00Z", "2025-10-26T14:00:00Z")

    missing = missing_windows(time_range, {JCI: {SEPTEMBER: OCTOBER}})

    assert missing == (MissingWindow(JCI, time_range.start, time_range.end),)


def test_supported_end_is_the_latest_whole_second() -> None:
    now = at("2026-12-14T12:00:00.999999Z")
    whole_second = utc_range("2026-12-14T11:00:00Z", "2026-12-14T12:00:00Z")
    fraction_later = TimeRange(at("2026-12-14T11:00:00Z"), now)

    check_supported(whole_second, history_start=HISTORY_START, now=now, limit=LIMIT)
    with pytest.raises(UnsupportedRangeError) as refused:
        check_supported(fraction_later, history_start=HISTORY_START, now=now, limit=LIMIT)

    assert refused.value.end == at("2026-12-14T12:00:00Z")
