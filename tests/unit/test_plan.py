"""The sync's work list: which station-months are due, and in what order (all times UTC)."""

from datetime import UTC, date, datetime

import pytest

from aemet_antarctic.core.coverage import first_supported_instant
from aemet_antarctic.core.observations import MonthWindow, StationId
from aemet_antarctic.core.plan import MonthWork, configured_months, plan_from, plan_run

JCI = StationId.JUAN_CARLOS_I
GDC = StationId.GABRIEL_DE_CASTILLA
BOTH = frozenset(StationId)
NOW = datetime(2025, 11, 15, 12, 0, tzinfo=UTC)
JULY_TO_NOVEMBER = tuple(MonthWindow.of(2025, month) for month in range(7, 12))


def work(month: int, *stations: StationId, year: int = 2025) -> MonthWork:
    return MonthWork(MonthWindow.of(year, month), frozenset(stations))


def start_of(month: int) -> datetime:
    return datetime(2025, month, 1, tzinfo=UTC)


def test_plan_orders_due_work() -> None:
    # Due 55 minutes after a recent month's success and 7 days minus 5 minutes after an older one's.
    ledger = {
        (JCI, start_of(11)): datetime(2025, 11, 15, 11, 5, 0, tzinfo=UTC),
        (GDC, start_of(11)): datetime(2025, 11, 15, 11, 5, 1, tzinfo=UTC),
        (JCI, start_of(10)): datetime(2025, 11, 14, 12, 0, tzinfo=UTC),
        (GDC, start_of(10)): datetime(2025, 11, 14, 12, 0, tzinfo=UTC),
        (JCI, start_of(8)): datetime(2025, 11, 8, 12, 5, tzinfo=UTC),
        (JCI, start_of(7)): datetime(2025, 11, 1, 12, 0, tzinfo=UTC),
    }

    plan = plan_run(JULY_TO_NOVEMBER, ledger, NOW)

    assert plan == (
        work(11, JCI),
        work(10, JCI, GDC),
        work(9, JCI, GDC),
        work(8, JCI, GDC),
        work(7, JCI, GDC),
    )


def test_acquired_older_months_follow_oldest_success_first_and_skip_fresh_ones() -> None:
    ledger = {
        # November and October: fresh, so not due.
        **{
            (s, start_of(m)): datetime(2025, 11, 15, 11, 30, tzinfo=UTC)
            for s in BOTH
            for m in (10, 11)
        },
        # September: only Juan Carlos I is due (8 days); Gabriel de Castilla is 6 days old.
        (JCI, start_of(9)): datetime(2025, 11, 7, 12, 0, tzinfo=UTC),
        (GDC, start_of(9)): datetime(2025, 11, 9, 12, 0, tzinfo=UTC),
        # August: both due; its oldest success (20 days) is older than July's.
        (JCI, start_of(8)): datetime(2025, 10, 26, 12, 0, tzinfo=UTC),
        (GDC, start_of(8)): datetime(2025, 11, 7, 0, 0, tzinfo=UTC),
        # July: both due, 10 days.
        (JCI, start_of(7)): datetime(2025, 11, 5, 12, 0, tzinfo=UTC),
        (GDC, start_of(7)): datetime(2025, 11, 5, 12, 0, tzinfo=UTC),
    }

    plan = plan_run(JULY_TO_NOVEMBER, ledger, NOW)

    assert plan == (work(8, JCI, GDC), work(7, JCI, GDC), work(9, JCI))


def test_unknown_months_are_newest_first_after_the_recent_ones() -> None:
    plan = plan_run(JULY_TO_NOVEMBER, {}, NOW)

    assert plan == tuple(work(month, JCI, GDC) for month in (11, 10, 9, 8, 7))


def test_previous_month_is_recent_across_the_year_end() -> None:
    now = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    four_days_ago = datetime(2026, 1, 6, 12, 0, tzinfo=UTC)
    months = (MonthWindow.of(2025, 11), MonthWindow.of(2025, 12), MonthWindow.of(2026, 1))
    ledger = {(s, m.start): four_days_ago for s in BOTH for m in months}

    plan = plan_run(months, ledger, now)

    assert plan == (work(1, JCI, GDC, year=2026), work(12, JCI, GDC))


def test_from_rechecks_every_month_through_the_current_one() -> None:
    plan = plan_from(JULY_TO_NOVEMBER, MonthWindow.of(2025, 9))

    assert plan == (work(9, JCI, GDC), work(10, JCI, GDC), work(11, JCI, GDC))


def test_configured_months_run_from_history_start_through_the_current_month() -> None:
    months = configured_months(date(2025, 11, 1), datetime(2026, 1, 31, 23, 59, tzinfo=UTC))

    assert months == (
        MonthWindow.of(2025, 10),  # holds Madrid's first hour of November
        MonthWindow.of(2025, 11),
        MonthWindow.of(2025, 12),
        MonthWindow.of(2026, 1),
    )


@pytest.mark.parametrize(
    ("history_start", "instant", "first_month"),
    [
        (date(2025, 1, 1), datetime(2024, 12, 31, 23, 0, tzinfo=UTC), MonthWindow.of(2024, 12)),
        (date(2025, 7, 1), datetime(2025, 6, 30, 22, 0, tzinfo=UTC), MonthWindow.of(2025, 6)),
        (date(1988, 6, 1), datetime(1988, 5, 31, 22, 0, tzinfo=UTC), MonthWindow.of(1988, 5)),
    ],
    ids=["winter", "summer", "earliest allowed"],
)
@pytest.mark.usefixtures("every_server_zone")
def test_configured_months_cover_the_first_madrid_midnight(
    history_start: date, instant: datetime, first_month: MonthWindow
) -> None:
    assert first_supported_instant(history_start) == instant
    assert configured_months(history_start, NOW)[0] == first_month


def test_current_month_is_left_out_at_its_first_instant() -> None:
    months = configured_months(date(2025, 10, 1), datetime(2025, 12, 1, tzinfo=UTC))

    assert months == (MonthWindow.of(2025, 9), MonthWindow.of(2025, 10), MonthWindow.of(2025, 11))
