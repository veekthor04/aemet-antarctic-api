"""`MonthWindow` spans one UTC calendar month, whatever the server's time zone."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from aemet_antarctic.core.observations import MonthWindow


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
