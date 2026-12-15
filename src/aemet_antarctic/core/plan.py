"""The sync's work list: which station-months are due, and the order to fetch them in."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final

from aemet_antarctic.core.coverage import first_supported_instant
from aemet_antarctic.core.observations import MonthWindow, StationId

# Runs are hourly and a success is stamped a little after its run starts; without the slack the
# next run would find the month a few seconds short of due and skip it.
SCHEDULER_SLACK: Final = timedelta(minutes=5)
RECENT_REFRESH: Final = timedelta(hours=1) - SCHEDULER_SLACK  # current and previous UTC months
OLDER_REFRESH: Final = timedelta(days=7) - SCHEDULER_SLACK


@dataclass(frozen=True, slots=True)
class MonthWork:
    """One UTC month to fetch, for the stations to request in one combined call."""

    window: MonthWindow
    stations: frozenset[StationId]


def configured_months(history_start: date, now: datetime) -> tuple[MonthWindow, ...]:
    """Every UTC month from the one holding the first supported instant to now's, oldest first.

    The first is the one before `history_start`'s month: it holds that month's start in Madrid.
    The current month is left out during its first second: coverage is kept in whole seconds, so
    nothing in it can be recorded as checked yet.
    """
    now = now.replace(microsecond=0)
    first = first_supported_instant(history_start)
    months = []
    month = MonthWindow.of(first.year, first.month)
    while month.start < now:
        months.append(month)
        month = MonthWindow.of(month.end.year, month.end.month)
    return tuple(months)


def plan_run(
    months: Sequence[MonthWindow],
    ledger: Mapping[tuple[StationId, datetime], datetime],
    now: datetime,
) -> tuple[MonthWork, ...]:
    """The due work, in the design's order: recent months (current first); then older months with
    a never-acquired station, newest first; then the other due months, oldest success first.

    `ledger` maps `(station, month_start)` to its `last_success_at`; a station-month without a row
    is unknown and always eligible.
    """
    current = MonthWindow.of(now.year, now.month)
    last_day_before = current.start - timedelta(days=1)
    previous_start = MonthWindow.of(last_day_before.year, last_day_before.month).start
    recent: list[MonthWork] = []
    never_acquired: list[MonthWork] = []
    oldest_success: list[tuple[datetime, MonthWork]] = []
    for month in sorted(months, key=lambda m: m.start, reverse=True):
        is_recent = month.start >= previous_start
        refresh = RECENT_REFRESH if is_recent else OLDER_REFRESH
        successes = {s: ledger.get((s, month.start)) for s in StationId}
        eligible = frozenset(
            station
            for station, success in successes.items()
            if success is None or now - success >= refresh
        )
        if not eligible:
            continue
        work = MonthWork(month, eligible)
        known = [success for s in eligible if (success := successes[s]) is not None]
        if is_recent:
            recent.append(work)
        elif len(known) < len(eligible):
            never_acquired.append(work)
        else:
            oldest_success.append((min(known), work))
    oldest_success.sort(key=lambda pair: pair[0])
    return (*recent, *never_acquired, *(work for _, work in oldest_success))


def plan_from(months: Sequence[MonthWindow], start: MonthWindow) -> tuple[MonthWork, ...]:
    """Every month from `start` on, oldest first, for both stations, due or not."""
    return tuple(
        MonthWork(month, frozenset(StationId))
        for month in sorted(months, key=lambda m: m.start)
        if month.start >= start.start
    )
