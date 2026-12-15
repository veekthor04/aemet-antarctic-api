"""Writes to the store, on the caller's connection and inside the caller's transaction."""

from datetime import UTC, datetime

from sqlalchemy import func, or_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from aemet_antarctic.adapters.aemet.client import MonthFetch
from aemet_antarctic.adapters.db.models import (
    SOURCE_STATE_KEY,
    ObservationRow,
    SourceState,
    Station,
    StationMonth,
)
from aemet_antarctic.core.observations import Field, MonthWindow


async def save_month(
    conn: AsyncConnection,
    window: MonthWindow,
    fetch: MonthFetch,
    *,
    checked_until: datetime,
    now: datetime,
) -> int:
    """Store a fetched month and record each requested station as checked up to `checked_until`;
    the number of readings written, new or changed (an unchanged reading is not rewritten).

    Never commits: the caller's transaction makes the rows and their coverage one change. Rows are
    upserted, never deleted; coverage never moves back. Raises `ValueError` before writing anything
    when the input is inconsistent.
    """
    _check_cutoff(window, fetch, checked_until, now)
    for station, name in fetch.names.items():
        await conn.execute(update(Station).where(Station.station_id == station).values(name=name))
    written = await _upsert_observations(conn, fetch, now) if fetch.observations else 0
    ledger = insert(StationMonth).values(
        [
            {
                "station_id": station,
                "month_start": window.start,
                "checked_until": checked_until,
                "last_success_at": now,
            }
            for station in sorted(fetch.stations)
        ]
    )
    await conn.execute(
        ledger.on_conflict_do_update(
            index_elements=[StationMonth.station_id, StationMonth.month_start],
            set_={
                # A later run with an earlier cutoff (clock skew) never shrinks coverage.
                "checked_until": func.greatest(
                    StationMonth.checked_until, ledger.excluded.checked_until
                ),
                "last_success_at": ledger.excluded.last_success_at,
            },
        )
    )
    return written


async def _upsert_observations(conn: AsyncConnection, fetch: MonthFetch, now: datetime) -> int:
    """Insert new rows; rewrite a stored row, with `ingested_at = now`, only if a value changed.

    The number of rows the database wrote.
    """
    upsert = insert(ObservationRow)
    columns = ObservationRow.__table__.c
    changed = [columns[field].is_distinct_from(upsert.excluded[field]) for field in Field]
    result = await conn.execute(
        upsert.on_conflict_do_update(
            index_elements=[ObservationRow.station_id, ObservationRow.observed_at],
            set_={name: upsert.excluded[name] for name in (*Field, "ingested_at")},
            where=or_(*changed),
        ),
        [
            {
                "station_id": o.station_id,
                "observed_at": o.observed_at,
                **{field: getattr(o, field) for field in Field},
                "ingested_at": now,
            }
            for o in fetch.observations
        ],
        # Kept for an executemany, so `rowcount` is the database's count of rows written.
        execution_options={"preserve_rowcount": True},
    )
    return result.rowcount


def _check_cutoff(
    window: MonthWindow, fetch: MonthFetch, checked_until: datetime, now: datetime
) -> None:
    """`ValueError` unless the cutoff fits the window, `now` and the fetched rows."""
    if checked_until.utcoffset() is None or now.utcoffset() is None:
        raise ValueError("checked_until and now must be aware")
    # As UTC: two times in one ZoneInfo compare by wall clock, ignoring `fold`.
    cutoff = checked_until.astimezone(UTC)
    if not window.start < cutoff <= window.end:
        raise ValueError("checked_until must be after the window's start and at most its end")
    if cutoff > now.astimezone(UTC):  # nothing after the time of the request has been checked
        raise ValueError("checked_until must not be after now")
    if any(not window.start <= o.observed_at < cutoff for o in fetch.observations):
        raise ValueError("every observation must be in [window start, checked_until)")


async def save_cooldown(conn: AsyncConnection, until: datetime) -> None:
    """Record AEMET's long pause: no run calls AEMET before `until`, across restarts."""
    await conn.execute(
        update(SourceState)
        .where(SourceState.id == SOURCE_STATE_KEY)
        .values(upstream_not_before=until)
    )
