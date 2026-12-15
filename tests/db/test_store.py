"""`save_month` stores a month's rows and its coverage together, in the caller's transaction."""

import dataclasses
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from aemet_antarctic.adapters.aemet.client import MonthFetch
from aemet_antarctic.adapters.aemet.payload import parse_download
from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.adapters.db.models import ObservationRow, Station, StationMonth
from aemet_antarctic.adapters.db.store import save_month
from aemet_antarctic.core.observations import MonthWindow, Observation, StationId
from tests.helpers import Postgres, migrated_database
from tests.unit.aemet.builders import fixture

JCI = StationId.JUAN_CARLOS_I
GDC = StationId.GABRIEL_DE_CASTILLA
OCTOBER = MonthWindow.of(2025, 10)
OCTOBER_START = datetime(2025, 10, 1, tzinfo=UTC)
NOVEMBER_START = datetime(2025, 11, 1, tzinfo=UTC)
SAVED_AT = datetime(2025, 11, 1, 6, 0, tzinfo=UTC)

pytestmark = pytest.mark.anyio


def reading(at: datetime, temperature: float | None = 1.0, station: StationId = JCI) -> Observation:
    return Observation(station, at, temperature, 950.0, 3.0)


def month(*observations: Observation, empty: frozenset[StationId] = frozenset()) -> MonthFetch:
    """A fetch with a name for each station that has rows."""
    names = {o.station_id: f"Station {o.station_id}" for o in observations}
    return MonthFetch(observations, names, empty, None)


async def stored(conn: AsyncConnection) -> list[tuple[Any, ...]]:
    o = ObservationRow
    query = select(
        o.station_id, o.observed_at, o.temperature, o.pressure, o.wind_speed, o.ingested_at
    ).order_by(o.station_id, o.observed_at)
    return [tuple(row) for row in await conn.execute(query)]


async def ledger(conn: AsyncConnection) -> list[tuple[Any, ...]]:
    m = StationMonth
    query = select(m.station_id, m.month_start, m.checked_until, m.last_success_at).order_by(
        m.station_id, m.month_start
    )
    return [tuple(row) for row in await conn.execute(query)]


async def names(conn: AsyncConnection) -> Mapping[str, str | None]:
    rows = await conn.execute(select(Station.station_id, Station.name))
    return {row.station_id: row.name for row in rows}


async def test_saves_a_month_with_its_coverage(postgres: Postgres) -> None:
    observations, station_names = parse_download(
        fixture("download_89064_89070_2025-10-26.json"), OCTOBER, set(StationId)
    )
    # An all-missing reading is stored too, since AEMET did answer; the recording has none, so
    # one is blanked.
    last = dataclasses.replace(observations[-1], temperature=None, pressure=None, wind_speed=None)
    fetch = MonthFetch((*observations[:-1], last), station_names, frozenset(), None)

    # Its own database: the month is committed for real, then read on a second connection.
    engine = new_engine(migrated_database(postgres, "committed_month"))
    try:
        async with engine.connect() as writer:
            await save_month(writer, OCTOBER, fetch, checked_until=NOVEMBER_START, now=SAVED_AT)
            await writer.commit()
        async with engine.connect() as reader:
            rows, saved_names, saved_ledger = (
                await stored(reader),
                await names(reader),
                await ledger(reader),
            )
    finally:
        await engine.dispose()

    assert len(rows) == 302
    assert rows[0] == (
        "89064",
        datetime(2025, 10, 25, 22, 0, tzinfo=UTC),
        -2.0,
        1006.5,
        3.9,
        SAVED_AT,
    )
    assert rows[-1] == (
        "89070",
        datetime(2025, 10, 26, 23, 0, tzinfo=UTC),
        None,
        None,
        None,
        SAVED_AT,
    )
    assert [row[:5] for row in rows] == [dataclasses.astuple(o) for o in fetch.observations]
    assert saved_names == {
        "89064": "JCI Estacion meteorologica",
        "89070": "GdC Estacion meteorologica",
    }
    assert saved_ledger == [
        ("89064", OCTOBER_START, NOVEMBER_START, SAVED_AT),
        ("89070", OCTOBER_START, NOVEMBER_START, SAVED_AT),
    ]


@pytest.mark.parametrize(
    ("fetch", "stations_with_rows"),
    [
        (
            month(reading(datetime(2025, 10, 3, 12, 0, tzinfo=UTC)), empty=frozenset({GDC})),
            ["89064"],
        ),
        (month(empty=frozenset(StationId)), []),  # AEMET's "no data" answer: nothing for either
    ],
    ids=["one station empty", "both stations empty"],
)
async def test_empty_station_is_recorded_as_checked(
    connection: AsyncConnection, fetch: MonthFetch, stations_with_rows: list[str]
) -> None:
    await save_month(connection, OCTOBER, fetch, checked_until=NOVEMBER_START, now=SAVED_AT)

    assert [row[0] for row in await stored(connection)] == stations_with_rows
    assert (await names(connection))["89070"] is None
    assert await ledger(connection) == [
        ("89064", OCTOBER_START, NOVEMBER_START, SAVED_AT),
        ("89070", OCTOBER_START, NOVEMBER_START, SAVED_AT),
    ]


async def test_refresh_is_idempotent_and_updates_only_changed_rows(
    connection: AsyncConnection,
) -> None:
    first, second = (
        datetime(2025, 10, 3, 12, 0, tzinfo=UTC),
        datetime(2025, 10, 3, 12, 10, tzinfo=UTC),
    )
    original = month(reading(first, temperature=None), reading(second))
    corrected = month(reading(first, temperature=-4.5), reading(second))
    later = [SAVED_AT + timedelta(hours=hours) for hours in (1, 2, 3)]
    await save_month(connection, OCTOBER, original, checked_until=NOVEMBER_START, now=SAVED_AT)

    await save_month(connection, OCTOBER, original, checked_until=NOVEMBER_START, now=later[0])
    after_identical = await stored(connection)
    await save_month(connection, OCTOBER, corrected, checked_until=NOVEMBER_START, now=later[1])
    after_correction = await stored(connection)
    earlier_cutoff = datetime(2025, 10, 20, tzinfo=UTC)
    await save_month(connection, OCTOBER, corrected, checked_until=earlier_cutoff, now=later[2])

    assert after_identical == [
        ("89064", first, None, 950.0, 3.0, SAVED_AT),
        ("89064", second, 1.0, 950.0, 3.0, SAVED_AT),
    ]
    assert after_correction == [
        ("89064", first, -4.5, 950.0, 3.0, later[1]),
        ("89064", second, 1.0, 950.0, 3.0, SAVED_AT),
    ]
    assert await ledger(connection) == [("89064", OCTOBER_START, NOVEMBER_START, later[2])]


async def test_refresh_never_deletes(connection: AsyncConnection) -> None:
    first, second = (
        datetime(2025, 10, 3, 12, 0, tzinfo=UTC),
        datetime(2025, 10, 3, 12, 10, tzinfo=UTC),
    )
    await save_month(
        connection,
        OCTOBER,
        month(reading(first), reading(second)),
        checked_until=NOVEMBER_START,
        now=SAVED_AT,
    )

    later = SAVED_AT + timedelta(hours=1)
    await save_month(
        connection, OCTOBER, month(reading(second)), checked_until=NOVEMBER_START, now=later
    )

    assert [row[1] for row in await stored(connection)] == [first, second]


async def test_rollback_leaves_neither_rows_nor_coverage(connection: AsyncConnection) -> None:
    fetch = month(reading(datetime(2025, 10, 3, 12, 0, tzinfo=UTC)), empty=frozenset({GDC}))

    transaction = await connection.begin_nested()
    await save_month(connection, OCTOBER, fetch, checked_until=NOVEMBER_START, now=SAVED_AT)
    await transaction.rollback()

    assert await stored(connection) == []
    assert await ledger(connection) == []
    assert await names(connection) == {"89064": None, "89070": None}


AT_NOON = datetime(2025, 10, 3, 12, 0, tzinfo=UTC)
NAIVE_CUTOFF = NOVEMBER_START.replace(tzinfo=None)
NAIVE_NOW = SAVED_AT.replace(tzinfo=None)
# Madrid, 2025-10-26: 02:45 the first time is 00:45Z; 02:15 the second time is 01:15Z, later.
MADRID_FIRST_0245 = datetime(2025, 10, 26, 2, 45, tzinfo=ZoneInfo("Europe/Madrid"))
MADRID_SECOND_0215 = datetime(2025, 10, 26, 2, 15, fold=1, tzinfo=ZoneInfo("Europe/Madrid"))


@pytest.mark.parametrize(
    ("fetch", "checked_until", "now", "refusal"),
    [
        (month(reading(AT_NOON)), OCTOBER_START, SAVED_AT, "checked_until must be after"),
        (
            month(reading(AT_NOON)),
            NOVEMBER_START + timedelta(microseconds=1),
            SAVED_AT,
            "checked_until must be after",
        ),
        (month(reading(AT_NOON)), NAIVE_CUTOFF, SAVED_AT, "must be aware"),
        (month(reading(AT_NOON)), NOVEMBER_START, NAIVE_NOW, "must be aware"),
        (
            month(reading(datetime(2025, 10, 20, tzinfo=UTC))),
            datetime(2025, 10, 20, tzinfo=UTC),
            SAVED_AT,
            "every observation",
        ),
        (
            month(reading(datetime(2025, 10, 26, 0, 45, tzinfo=UTC))),
            MADRID_FIRST_0245,
            SAVED_AT,
            "every observation",
        ),
        (
            month(reading(datetime(2025, 9, 30, 23, 50, tzinfo=UTC))),
            NOVEMBER_START,
            SAVED_AT,
            "every observation",
        ),
        (
            month(reading(AT_NOON)),
            NOVEMBER_START,
            datetime(2025, 10, 14, 12, 0, tzinfo=UTC),
            "checked_until must not be after now",
        ),
        (month(reading(AT_NOON)), MADRID_SECOND_0215, MADRID_FIRST_0245, "not be after now"),
    ],
    ids=[
        "cutoff at window start",
        "cutoff after window end",
        "naive cutoff",
        "naive now",
        "observation at cutoff",
        "observation at a Madrid cutoff",
        "observation before window",
        "cutoff after now",
        "cutoff after now across the autumn fold",
    ],
)
async def test_refuses_inconsistent_input_before_writing(
    connection: AsyncConnection,
    fetch: MonthFetch,
    checked_until: datetime,
    now: datetime,
    refusal: str,
) -> None:
    with pytest.raises(ValueError, match=refusal):
        await save_month(connection, OCTOBER, fetch, checked_until=checked_until, now=now)

    assert await stored(connection) == []
    assert await ledger(connection) == []
    assert await names(connection) == {"89064": None, "89070": None}


@pytest.mark.usefixtures("every_server_zone")
async def test_instants_survive_a_non_utc_server(
    postgres: Postgres, connection: AsyncConnection
) -> None:
    written = datetime(2025, 10, 26, 12, 50, tzinfo=UTC)  # 01:50 the next day in Auckland
    await connection.execute(
        insert(ObservationRow).values(
            station_id="89064",
            observed_at=written,
            temperature=None,
            pressure=None,
            wind_speed=None,
            ingested_at=written,
        )
    )

    read = (await connection.execute(select(ObservationRow.observed_at))).scalar_one()

    with psycopg.connect(postgres.dsn("store")) as raw:
        assert raw.execute("SHOW timezone").fetchall() == [("Pacific/Auckland",)]
    assert read == written
    assert read.utcoffset() == timedelta(0)
