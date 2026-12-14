"""Stations, ten-minute observations and the UTC month windows they are fetched in."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from enum import StrEnum
from typing import Self


def next_month(day: date) -> date:
    """The first day of the month after the one holding `day`."""
    return date(day.year + day.month // 12, day.month % 12 + 1, 1)


class StationId(StrEnum):
    """The supported AEMET Antarctic stations."""

    JUAN_CARLOS_I = "89064"
    GABRIEL_DE_CASTILLA = "89070"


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


@dataclass(frozen=True, slots=True)
class MonthWindow:
    """One UTC calendar month as a half-open interval of aware UTC instants."""

    start: datetime
    end: datetime

    @classmethod
    def of(cls, year: int, month: int) -> Self:
        """The window from the first instant of `month` to the first of the next, in UTC."""
        first = date(year, month, 1)
        return cls(
            datetime.combine(first, time(), UTC), datetime.combine(next_month(first), time(), UTC)
        )
