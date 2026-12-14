"""Stations, ten-minute observations and the UTC month windows they are fetched in."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from enum import StrEnum
from typing import Final, Self

from aemet_antarctic.core.local_time import is_utc


def next_month(day: date) -> date:
    """The first day of the month after the one holding `day`."""
    return date(day.year + day.month // 12, day.month % 12 + 1, 1)


class StationId(StrEnum):
    """The supported AEMET Antarctic stations."""

    JUAN_CARLOS_I = "89064"
    GABRIEL_DE_CASTILLA = "89070"


# The names callers may use for a station; AEMET's own `nombre` differs and is stored.
STATION_NAMES: Final[Mapping[StationId, str]] = {
    StationId.JUAN_CARLOS_I: "Juan Carlos I",
    StationId.GABRIEL_DE_CASTILLA: "Gabriel de Castilla",
}


class Field(StrEnum):
    """A measured field; each value is the matching `Observation` attribute name."""

    TEMPERATURE = "temperature"
    PRESSURE = "pressure"
    WIND_SPEED = "wind_speed"


@dataclass(frozen=True, slots=True)
class Observation:
    """One ten-minute reading; `None` is a missing value, never zero."""

    station_id: StationId
    observed_at: datetime
    temperature: float | None
    pressure: float | None
    wind_speed: float | None

    def __post_init__(self) -> None:
        if not is_utc(self.observed_at):
            raise ValueError("observed_at must be an aware UTC instant")


@dataclass(frozen=True, slots=True)
class MonthWindow:
    """One UTC calendar month as a half-open interval of aware UTC instants."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if not (is_utc(self.start) and is_utc(self.end)):
            raise ValueError("a MonthWindow is exactly one UTC calendar month")
        first = self.start.date().replace(day=1)
        if (self.start, self.end) != (_utc_midnight(first), _utc_midnight(next_month(first))):
            raise ValueError("a MonthWindow is exactly one UTC calendar month")

    @classmethod
    def of(cls, year: int, month: int) -> Self:
        """The window from the first instant of `month` to the first of the next, in UTC."""
        first = date(year, month, 1)
        return cls(_utc_midnight(first), _utc_midnight(next_month(first)))


def _utc_midnight(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)
