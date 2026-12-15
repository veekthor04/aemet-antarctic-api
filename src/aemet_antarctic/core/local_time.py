"""Resolve request times to aware UTC instants and render instants in Madrid time.

Madrid's rules come from the system time-zone database; the DST tests guard it.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Final, Self
from zoneinfo import ZoneInfo

MADRID: Final = ZoneInfo("Europe/Madrid")


def is_utc(instant: datetime) -> bool:
    """Aware with a zero offset; a naive value's offset is None."""
    return instant.utcoffset() == timedelta(0)


class TimeInputError(Exception):
    """Base for a request time that can't be resolved to one instant."""


class NonexistentLocalTimeError(TimeInputError):
    """A naive time in Madrid's spring gap, which the clocks skip."""

    def __init__(self, value: datetime) -> None:
        super().__init__(f"{value.isoformat()} does not exist in Europe/Madrid")
        self.value = value


class AmbiguousLocalTimeError(TimeInputError):
    """A naive time in the repeated autumn hour; `offsets` holds both, earlier instant first."""

    def __init__(self, value: datetime, offsets: tuple[timedelta, timedelta]) -> None:
        super().__init__(f"{value.isoformat()} happens twice in Europe/Madrid")
        self.value = value
        self.offsets = offsets


class TimeOutOfRangeError(TimeInputError):
    """An aware time whose UTC instant falls outside the range `datetime` can hold."""

    def __init__(self, value: datetime) -> None:
        super().__init__(f"{value.isoformat()} is out of range")
        self.value = value


class EmptyRangeError(TimeInputError):
    """A range whose end does not follow its start; both bounds are aware instants."""

    def __init__(self, start: datetime, end: datetime) -> None:
        super().__init__(f"end {end.isoformat()} does not follow start {start.isoformat()}")
        self.start = start
        self.end = end


def to_utc(value: datetime) -> datetime:
    """The UTC instant of `value`: its own offset if it has one, else Madrid local time."""
    if value.utcoffset() is not None:
        try:
            return value.astimezone(UTC)
        except OverflowError as error:
            raise TimeOutOfRangeError(value) from error
    return _madrid_local_to_utc(value)


def _madrid_local_to_utc(value: datetime) -> datetime:
    # zoneinfo silently picks an instant for a gap or repeated time, so both folds are tried
    # and a candidate counts only if its instant comes back as the same wall-clock time.
    instants = [value.replace(tzinfo=MADRID, fold=fold).astimezone(UTC) for fold in (0, 1)]
    real = [
        instant for instant in instants if instant.astimezone(MADRID).replace(tzinfo=None) == value
    ]
    if not real:
        raise NonexistentLocalTimeError(value)
    earlier, later = min(real), max(real)
    if earlier != later:
        offsets = (value - earlier.replace(tzinfo=None), value - later.replace(tzinfo=None))
        raise AmbiguousLocalTimeError(value, offsets)
    return earlier


def to_madrid(instant: datetime) -> datetime:
    """`instant` shown in Madrid time with its offset; a naive value is a programming error."""
    if instant.utcoffset() is None:
        raise ValueError(f"cannot render naive datetime {instant.isoformat()}")
    return instant.astimezone(MADRID)


def madrid_midnight(day: date) -> datetime:
    """The UTC instant at which `day` starts in Madrid."""
    # Madrid midnight exists and is unambiguous since 1978 (clocks change at 02:00 and 03:00),
    # before the stations' history starts in 1988; zoneinfo shows midnight changes up to 1977.
    return datetime.combine(day, time(), MADRID).astimezone(UTC)


@dataclass(frozen=True, slots=True)
class TimeRange:
    """A half-open range (`start <= t < end`) of aware UTC instants whose end follows its start."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if not (is_utc(self.start) and is_utc(self.end)):
            raise ValueError("a TimeRange holds aware UTC instants")
        if self.end <= self.start:
            raise EmptyRangeError(self.start, self.end)

    @classmethod
    def resolve(cls, start: datetime, end: datetime) -> Self:
        """Resolve both bounds with `to_utc`; `EmptyRangeError` unless `end` is after `start`."""
        return cls(to_utc(start), to_utc(end))
