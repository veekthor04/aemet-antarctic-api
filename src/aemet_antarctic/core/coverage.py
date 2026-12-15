"""What a request may ask for and what the store can answer: supported bounds and coverage."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final

from aemet_antarctic.core.local_time import TimeRange, madrid_midnight
from aemet_antarctic.core.observations import MonthWindow, StationId

# A Madrid month with the autumn clock change lasts an hour more than its days.
EXTRA_HOUR: Final = timedelta(hours=1)


class UnsupportedRangeError(Exception):
    """A range outside the supported history, in the future or over the work limit."""

    def __init__(self, reason: str, start: datetime, end: datetime) -> None:
        super().__init__(reason)
        self.start = start
        self.end = end


@dataclass(frozen=True, slots=True)
class MissingWindow:
    """Part of a requested range whose acquisition is unknown for one station."""

    station_id: StationId
    start: datetime
    end: datetime


class DataNotReadyError(Exception):
    """Some of the requested range has never been acquired."""

    def __init__(self, windows: tuple[MissingWindow, ...]) -> None:
        super().__init__("part of the range has not been acquired yet")
        self.windows = windows


def first_supported_instant(history_start: date) -> datetime:
    """The Madrid start of `history_start`'s month: an hour or two before the UTC month's."""
    return madrid_midnight(history_start.replace(day=1))


def check_supported(
    time_range: TimeRange, *, history_start: date, now: datetime, limit: timedelta
) -> None:
    """`UnsupportedRangeError` unless the range is supported and at most `limit` plus an hour long.

    The supported history runs from `first_supported_instant(history_start)` to `now`.
    """
    earliest = first_supported_instant(history_start)
    # The latest whole second, so the bound can be sent back in the API's exact time form.
    latest = now.replace(microsecond=0)
    if time_range.start < earliest:
        reason = "the range starts before the supported history"
    elif time_range.end > latest:
        reason = "the range ends after now"
    elif time_range.end - time_range.start > limit + EXTRA_HOUR:
        reason = f"the range is longer than {limit.days} days"
    else:
        return
    raise UnsupportedRangeError(reason, earliest, latest)


def missing_windows(
    time_range: TimeRange, ledgers: Mapping[StationId, Mapping[datetime, datetime]]
) -> tuple[MissingWindow, ...]:
    """The unacquired parts of the range, per station in the given order, then per UTC month.

    `ledgers` maps each requested station to its ledger rows, `month_start -> checked_until`; a
    month is acquired from its start up to `checked_until`, and not at all without a row.
    """
    missing = []
    for station, checked in ledgers.items():
        month = MonthWindow.of(time_range.start.year, time_range.start.month)
        while month.start < time_range.end:
            start = max(time_range.start, month.start, checked.get(month.start, month.start))
            end = min(time_range.end, month.end)
            if start < end:
                missing.append(MissingWindow(station, start, end))
            month = MonthWindow.of(month.end.year, month.end.month)
    return tuple(missing)
