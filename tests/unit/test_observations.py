"""`MonthWindow` is one UTC calendar month and `Observation` an aware UTC reading."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from aemet_antarctic.core.observations import MonthWindow, Observation, StationId

OCTOBER_START = datetime(2025, 10, 1, tzinfo=UTC)
NOVEMBER_START = datetime(2025, 11, 1, tzinfo=UTC)


@pytest.mark.parametrize("zone", ["Europe/Madrid", "Pacific/Chatham"])
@pytest.mark.parametrize(
    ("year", "month", "start", "end"),
    [
        (2026, 3, datetime(2026, 3, 1, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC)),
        (2026, 10, datetime(2026, 10, 1, tzinfo=UTC), datetime(2026, 11, 1, tzinfo=UTC)),
        (2024, 2, datetime(2024, 2, 1, tzinfo=UTC), datetime(2024, 3, 1, tzinfo=UTC)),
        (2025, 12, datetime(2025, 12, 1, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)),
    ],
)
def test_month_window_spans_the_utc_calendar_month(
    zone: str,
    year: int,
    month: int,
    start: datetime,
    end: datetime,
    server_tz: Callable[[str], None],
) -> None:
    server_tz(zone)

    window = MonthWindow.of(year, month)

    assert (window.start, window.end) == (start, end)
    assert window.start.utcoffset() == window.end.utcoffset() == UTC.utcoffset(None)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (OCTOBER_START, datetime(2025, 10, 31, tzinfo=UTC)),
        (OCTOBER_START, datetime(2025, 12, 1, tzinfo=UTC)),
        (datetime(2025, 10, 2, tzinfo=UTC), datetime(2025, 11, 2, tzinfo=UTC)),
        (datetime(2025, 10, 1, tzinfo=timezone(timedelta(hours=13))), NOVEMBER_START),
        (OCTOBER_START.replace(tzinfo=None), NOVEMBER_START.replace(tzinfo=None)),
    ],
    ids=["short of the month", "two months", "not the first", "local month start", "naive"],
)
def test_month_window_refuses_anything_but_one_utc_month(start: datetime, end: datetime) -> None:
    with pytest.raises(ValueError, match="one UTC calendar month"):
        MonthWindow(start, end)


@pytest.mark.parametrize(
    "observed_at",
    [
        datetime(2025, 10, 3, 12, 0),  # noqa: DTZ001 the input under test
        datetime(2025, 10, 3, 14, 0, tzinfo=ZoneInfo("Europe/Madrid")),  # 12:00Z, but not UTC
    ],
    ids=["naive", "Madrid"],
)
def test_observation_refuses_a_time_that_is_not_aware_utc(observed_at: datetime) -> None:
    with pytest.raises(ValueError, match="aware UTC"):
        Observation(StationId.JUAN_CARLOS_I, observed_at, 1.0, 2.0, 3.0)
