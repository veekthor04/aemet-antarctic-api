"""The Alembic migration builds the models' schema, seeds its fixed rows and reverses cleanly.

`alembic check` doesn't compare check constraints, so the migrated schema's checks are tried here.
"""

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import psycopg
import pytest
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.adapters.db.models import Base, SourceState, StationMonth
from aemet_antarctic.core.observations import StationId
from tests.helpers import Postgres, run_alembic

TABLES = {"stations", "observations", "station_months", "source_state"}


def tables(dsn: str) -> set[str]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        return {name for (name,) in rows} - {"alembic_version"}


def check_constraints(dsn: str) -> set[tuple[str, str]]:
    """Each check constraint's name and definition, as PostgreSQL normalises it."""
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE contype = 'c' AND conrelid <> 0"  # table checks, not the catalog's domains
        )
        return set(rows)


def test_migration_creates_and_removes_the_schema(postgres: Postgres) -> None:
    url = postgres.new_database("migration_round_trip")
    dsn = postgres.dsn("migration_round_trip")

    upgraded = run_alembic(url, "upgrade", "head")

    assert upgraded.returncode == 0, upgraded.stderr
    assert tables(dsn) == TABLES
    with psycopg.connect(dsn) as conn:
        stations = conn.execute("SELECT station_id, name FROM stations ORDER BY 1").fetchall()
        state = conn.execute("SELECT upstream_not_before FROM source_state").fetchall()
    checked = run_alembic(url, "check")
    downgraded = run_alembic(url, "downgrade", "base")
    removed = tables(dsn)
    upgraded_again = run_alembic(url, "upgrade", "head")

    assert stations == [(StationId.JUAN_CARLOS_I, None), (StationId.GABRIEL_DE_CASTILLA, None)]
    assert state == [(None,)]
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert downgraded.returncode == 0, downgraded.stderr
    assert removed == set()
    assert upgraded_again.returncode == 0, upgraded_again.stderr
    assert tables(dsn) == TABLES


OCTOBER_START = datetime(2025, 10, 1, tzinfo=UTC)
NOVEMBER_START = datetime(2025, 11, 1, tzinfo=UTC)
AUCKLAND_SUMMER = timezone(timedelta(hours=13))


def station_month(month_start: datetime, checked_until: datetime) -> dict[str, Any]:
    return {
        "station_id": StationId.JUAN_CARLOS_I,
        "month_start": month_start,
        "checked_until": checked_until,
        "last_success_at": NOVEMBER_START,
    }


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("table", "row", "constraint"),
    [
        (
            StationMonth,
            station_month(
                datetime(2025, 10, 1, tzinfo=AUCKLAND_SUMMER),
                datetime(2025, 10, 2, tzinfo=AUCKLAND_SUMMER),
            ),
            "ck_station_months_month_start",
        ),
        (
            StationMonth,
            station_month(OCTOBER_START, OCTOBER_START),
            "ck_station_months_checked_until",
        ),
        (
            StationMonth,
            station_month(OCTOBER_START, NOVEMBER_START + timedelta(microseconds=1)),
            "ck_station_months_checked_until",
        ),
        (SourceState, {"id": 2, "upstream_not_before": None}, "ck_source_state_single_row"),
    ],
    ids=[
        "month start not a UTC month",
        "cutoff at month start",
        "cutoff past month end",
        "second state row",
    ],
)
async def test_database_refuses_rows_breaking_its_invariants(
    connection: AsyncConnection, table: type[Any], row: dict[str, Any], constraint: str
) -> None:
    with pytest.raises(IntegrityError) as refusal:
        async with connection.begin_nested():
            await connection.execute(insert(table).values(row))

    assert isinstance(refusal.value.orig, psycopg.errors.CheckViolation)
    assert refusal.value.orig.diag.constraint_name == constraint


@pytest.mark.anyio
async def test_database_accepts_a_whole_month_of_coverage(connection: AsyncConnection) -> None:
    await connection.execute(
        insert(StationMonth).values(station_month(OCTOBER_START, NOVEMBER_START))
    )


@pytest.mark.anyio
async def test_models_and_migration_have_the_same_checks(
    postgres: Postgres, database_url: str
) -> None:
    engine = new_engine(postgres.new_database("from_models"))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()

    from_models = check_constraints(postgres.dsn("from_models"))

    assert len(from_models) == 3
    assert from_models == check_constraints(postgres.dsn("store"))
