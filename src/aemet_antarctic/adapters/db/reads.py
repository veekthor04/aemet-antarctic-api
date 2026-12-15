"""Reads from the store, on the caller's connection, and the snapshot the API reads in."""

import contextlib
from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Row, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from aemet_antarctic.adapters.db.models import (
    SOURCE_STATE_KEY,
    ObservationRow,
    SourceState,
    Station,
    StationMonth,
)
from aemet_antarctic.core.local_time import TimeRange
from aemet_antarctic.core.observations import Field, MonthWindow, StationId


@contextlib.asynccontextmanager
async def read_snapshot(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A connection inside one `REPEATABLE READ, READ ONLY` transaction, closed afterwards.

    Every read in it sees the store as of its first statement, whatever the sync commits meanwhile.
    """
    async with engine.connect() as conn:
        snapshot = await conn.execution_options(
            isolation_level="REPEATABLE READ", postgresql_readonly=True
        )
        async with snapshot.begin():
            yield snapshot


async def read_ledgers(
    conn: AsyncConnection, stations: Sequence[StationId], time_range: TimeRange
) -> dict[StationId, dict[datetime, datetime]]:
    """Each station's ledger rows (`month_start -> checked_until`) for the months the range touches.

    Every station gets an entry, in the given order, empty when none of its months has a row.
    """
    first_month = MonthWindow.of(time_range.start.year, time_range.start.month).start
    m = StationMonth
    rows = await conn.execute(
        select(m.station_id, m.month_start, m.checked_until).where(
            m.station_id.in_(stations),
            m.month_start >= first_month,
            m.month_start < time_range.end,
        )
    )
    ledgers: dict[StationId, dict[datetime, datetime]] = {station: {} for station in stations}
    for row in rows:
        ledgers[StationId(row.station_id)][row.month_start] = row.checked_until
    return ledgers


async def read_names(
    conn: AsyncConnection, stations: Sequence[StationId]
) -> dict[StationId, str | None]:
    """AEMET's name for each station; `None` until the source has returned a reading for it."""
    rows = await conn.execute(
        select(Station.station_id, Station.name).where(Station.station_id.in_(stations))
    )
    return {StationId(row.station_id): row.name for row in rows}


async def read_observations(
    conn: AsyncConnection, station: StationId, time_range: TimeRange, fields: Sequence[Field]
) -> Sequence[Row[Any]]:
    """The station's rows in `[start, end)` in time order: `observed_at` and the given fields.

    Rows, not mappings: each value is an attribute named like an `Observation`'s, as `aggregate`
    reads it.
    """
    o = ObservationRow
    columns = ObservationRow.__table__.c
    rows = await conn.execute(
        select(o.observed_at, *(columns[field] for field in fields))
        .where(
            o.station_id == station,
            o.observed_at >= time_range.start,
            o.observed_at < time_range.end,
        )
        .order_by(o.observed_at)
    )
    return rows.all()


async def read_success_times(conn: AsyncConnection) -> dict[tuple[StationId, datetime], datetime]:
    """Every ledger row's `last_success_at`, keyed by `(station, month_start)`."""
    m = StationMonth
    rows = await conn.execute(select(m.station_id, m.month_start, m.last_success_at))
    return {(StationId(row.station_id), row.month_start): row.last_success_at for row in rows}


async def read_cooldown(conn: AsyncConnection) -> datetime | None:
    """The instant before which AEMET asked not to be called, if any."""
    return await conn.scalar(
        select(SourceState.upstream_not_before).where(SourceState.id == SOURCE_STATE_KEY)
    )
