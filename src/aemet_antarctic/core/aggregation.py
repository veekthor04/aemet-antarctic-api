"""Group one station's readings into Madrid hours, days or months with per-field means."""

import math
import statistics
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Final, Protocol

from aemet_antarctic.core.local_time import MADRID, TimeRange, to_madrid
from aemet_antarctic.core.observations import Field, next_month

SLOT: Final = timedelta(minutes=10)
EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


class Period(StrEnum):
    """A calendar bucket length in Madrid time."""

    HOURLY = "hourly"
    DAILY = "daily"
    MONTHLY = "monthly"


class Reading(Protocol):
    """A reading with its instant; `aggregate` reads each requested field by name, as an attribute.

    An `Observation` is one; so is a stored row, already validated when it was written.
    """

    @property
    def observed_at(self) -> datetime: ...


@dataclass(frozen=True, slots=True)
class Bucket:
    """One period's means and sample counts; `start` is the Madrid bucket start as aware UTC."""

    start: datetime
    means: Mapping[Field, float | None]
    expected: int
    samples: Mapping[Field, int]


def aggregate(
    observations: Iterable[Reading],
    time_range: TimeRange,
    period: Period,
    fields: Sequence[Field],
) -> Iterator[Bucket]:
    """Yield every bucket overlapping `time_range`, reading `observations` lazily in time order.

    Only the current bucket's values are held. Readings up to the range end are checked for
    time order; one out of order raises `ValueError`.
    """
    readings = _ordered_within(observations, time_range)
    pending = next(readings, None)
    start = _bucket_start(time_range.start, period)
    while start < time_range.end:
        end = _next_start(start, period)
        values: dict[Field, list[float]] = {field: [] for field in fields}
        while pending is not None and pending.observed_at < end:
            for field in fields:
                value: float | None = getattr(pending, field)
                if value is not None:
                    values[field].append(value)
            pending = next(readings, None)
        yield Bucket(
            start=start,
            means={field: _mean(v) if v else None for field, v in values.items()},
            expected=_slots_before(min(end, time_range.end))
            - _slots_before(max(start, time_range.start)),
            samples={field: len(v) for field, v in values.items()},
        )
        start = end


def _mean(values: list[float]) -> float:
    try:
        return math.fsum(values) / len(values)
    except OverflowError:
        # Values near the float maximum overflow fsum's sum; statistics.mean sums exactly, as
        # fractions, which is slow but only needed here. Dividing first would lose cancellation.
        return statistics.mean(values)


def madrid_months(time_range: TimeRange) -> tuple[TimeRange, ...]:
    """The range cut at each Europe/Madrid month start, in order, covering it exactly.

    Every hourly, daily and monthly bucket fits inside one Madrid month, so aggregating each piece
    separately gives the same buckets as the whole range.
    """
    pieces = []
    start = time_range.start
    while start < time_range.end:
        end = min(_next_start(_bucket_start(start, Period.MONTHLY), Period.MONTHLY), time_range.end)
        pieces.append(TimeRange(start, end))
        start = end
    return tuple(pieces)


def _ordered_within(observations: Iterable[Reading], time_range: TimeRange) -> Iterator[Reading]:
    previous: datetime | None = None
    for observation in observations:
        if previous is not None and observation.observed_at < previous:
            raise ValueError(
                f"reading at {observation.observed_at.isoformat()} is out of time order"
            )
        previous = observation.observed_at
        if observation.observed_at >= time_range.end:
            return
        if observation.observed_at >= time_range.start:
            yield observation


def _bucket_start(instant: datetime, period: Period) -> datetime:
    """The Madrid start of the hour, day or month holding `instant`, as aware UTC."""
    local = to_madrid(instant)
    if period is Period.HOURLY:
        # replace keeps the fold, so the two 02:00 hours of autumn stay apart.
        return local.replace(minute=0, second=0, microsecond=0).astimezone(UTC)
    day = local.date() if period is Period.DAILY else local.date().replace(day=1)
    return _madrid_midnight(day)


def _next_start(start: datetime, period: Period) -> datetime:
    """The start of the bucket after the one starting at `start`."""
    if period is Period.HOURLY:
        # Madrid's offsets are whole hours, so each Madrid hour is one UTC hour; stepping the
        # wall clock would skip the second 02:00 in autumn.
        return start + timedelta(hours=1)
    first = to_madrid(start).date()
    if period is Period.DAILY:
        return _madrid_midnight(first + timedelta(days=1))
    return _madrid_midnight(next_month(first))


def _madrid_midnight(day: date) -> datetime:
    # Madrid midnight exists and is unambiguous since 1978 (clocks change at 02:00 and 03:00),
    # before the stations' history starts in 1988; zoneinfo shows midnight changes up to 1977.
    return datetime.combine(day, time(), MADRID).astimezone(UTC)


def _slots_before(instant: datetime) -> int:
    """The number of ten-minute UTC grid instants before `instant` since the epoch."""
    return -((EPOCH - instant) // SLOT)
