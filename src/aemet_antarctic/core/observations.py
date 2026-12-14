"""Stations, ten-minute observations and the UTC month windows they are fetched in."""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Self


class StationId(StrEnum):
    """The supported AEMET Antarctic stations."""

    JUAN_CARLOS_I = "89064"
    GABRIEL_DE_CASTILLA = "89070"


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
        start = datetime(year, month, 1, tzinfo=UTC)
        end = (
            datetime(year + 1, 1, 1, tzinfo=UTC) if month == 12 else start.replace(month=month + 1)
        )
        return cls(start, end)
