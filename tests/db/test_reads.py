"""Coverage and rows are read in one read-only snapshot, whatever the sync commits meanwhile."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import update
from sqlalchemy.exc import DBAPIError

from aemet_antarctic.adapters.aemet.client import MonthFetch
from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.adapters.db.models import Station
from aemet_antarctic.adapters.db.reads import (
    read_ledgers,
    read_names,
    read_observations,
    read_snapshot,
)
from aemet_antarctic.adapters.db.store import save_month
from aemet_antarctic.core.local_time import TimeRange
from aemet_antarctic.core.observations import Field, MonthWindow, Observation, StationId
from tests.helpers import Postgres, migrated_database

pytestmark = pytest.mark.anyio

JCI = StationId.JUAN_CARLOS_I
OCTOBER = MonthWindow.of(2025, 10)
DAY = TimeRange(datetime(2025, 10, 3, tzinfo=UTC), datetime(2025, 10, 4, tzinfo=UTC))
READING_AT = datetime(2025, 10, 3, 12, 0, tzinfo=UTC)


async def test_one_snapshot_for_coverage_and_rows(postgres: Postgres) -> None:
    engine = new_engine(migrated_database(postgres, "snapshot"))
    fetch = MonthFetch(
        (Observation(JCI, READING_AT, -1.5, 990.0, 4.2),), {JCI: "JCI"}, frozenset(), None
    )
    try:
        async with read_snapshot(engine) as snapshot:
            before = await read_ledgers(snapshot, [JCI], DAY)
            async with engine.begin() as writer:  # the sync commits while the request reads
                await save_month(
                    writer,
                    OCTOBER,
                    fetch,
                    checked_until=OCTOBER.end,
                    now=datetime(2025, 11, 2, tzinfo=UTC),
                )
            after = (
                await read_ledgers(snapshot, [JCI], DAY),
                await read_names(snapshot, [JCI]),
                await read_observations(snapshot, JCI, DAY, list(Field)),
            )
            with pytest.raises(DBAPIError, match="read-only transaction"):
                await snapshot.execute(update(Station).values(name="written"))
        async with read_snapshot(engine) as fresh:
            committed = (
                await read_ledgers(fresh, [JCI], DAY),
                await read_names(fresh, [JCI]),
                [
                    row._asdict()
                    for row in await read_observations(fresh, JCI, DAY, [Field.WIND_SPEED])
                ],
            )
    finally:
        await engine.dispose()

    assert before == {JCI: {}}
    assert after == ({JCI: {}}, {JCI: None}, [])
    assert committed == (
        {JCI: {OCTOBER.start: OCTOBER.end}},
        {JCI: "JCI"},
        [{"observed_at": READING_AT, "wind_speed": 4.2}],
    )
