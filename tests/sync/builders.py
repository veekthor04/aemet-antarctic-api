"""Plain builders for sync tests: an injected clock, a fake AEMET and a run with test inputs."""

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from aemet_antarctic.adapters.aemet.client import new_client
from aemet_antarctic.adapters.db.models import ObservationRow, SourceState, Station, StationMonth
from aemet_antarctic.entrypoints.sync import RunSummary, run_once
from tests.helpers import Postgres, migrated_database
from tests.unit.aemet.builders import fixture

KEY = "sync-test-key-not-real"
START = datetime(2025, 11, 15, 12, 0, tzinfo=UTC)
HISTORY_START = date(2025, 10, 1)
_ENVELOPE_MONTH = re.compile(r"/fechaini/([0-9]{4}-[0-9]{2})-01T")

type Answer = httpx.Response | Callable[[httpx.Request], Awaitable[httpx.Response]]


@dataclass(slots=True)
class Clock:
    """The run's clock: it moves only when the run sleeps or a test advances it."""

    now: datetime = START
    sleeps: list[float] = field(default_factory=list)
    on_sleep: Callable[[], Awaitable[None]] | None = None  # runs during each sleep

    def __call__(self) -> datetime:
        return self.now

    def advance(self, by: timedelta) -> None:
        self.now += by

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if self.on_sleep is not None:
            await self.on_sleep()
        self.now += timedelta(seconds=seconds)


def ok(content: bytes, **headers: str) -> httpx.Response:
    return httpx.Response(200, content=content, headers=headers)


def status(code: int, **headers: str) -> httpx.Response:
    return httpx.Response(code, headers=headers)


def success_envelope(month: str, **headers: str) -> httpx.Response:
    """A success envelope whose download link names the month, so the fake can answer it."""
    body = {"descripcion": "exito", "estado": 200, "datos": f"https://opendata.aemet.es/sh/{month}"}
    return ok(json.dumps(body).encode(), **headers)


NO_DATA = ok(fixture("envelope_404_no_data.json"))


@dataclass(slots=True)
class FakeAemet:
    """AEMET by month (`YYYY-MM`): envelope answers in order (the last repeats), then downloads.

    A month without answers gets AEMET's "no data" envelope. Envelope attempts are recorded with
    the clock's time.
    """

    clock: Clock
    envelopes: dict[str, list[Answer]] = field(default_factory=dict)
    downloads: dict[str, Answer] = field(default_factory=dict)
    attempts: list[tuple[str, datetime]] = field(default_factory=list)

    @property
    def months(self) -> list[str]:
        return [month for month, _ in self.attempts]

    @property
    def times(self) -> list[datetime]:
        return [at for _, at in self.attempts]

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if match := _ENVELOPE_MONTH.search(request.url.path):
            month = match[1]
            self.attempts.append((month, self.clock()))
            answers = self.envelopes.get(month, [NO_DATA])
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
        else:
            answer = self.downloads[request.url.path.rsplit("/", 1)[1]]
        return answer if isinstance(answer, httpx.Response) else await answer(request)


def new_store(postgres: Postgres) -> str:
    """A fresh migrated database: every run commits for real."""
    return migrated_database(postgres, f"sync_{uuid.uuid4().hex[:8]}")


async def run(
    engine: AsyncEngine,
    aemet: FakeAemet,
    *,
    history_start: date = HISTORY_START,
    start: date | None = None,
) -> RunSummary | None:
    async with new_client(httpx.MockTransport(aemet.handle)) as client:
        return await run_once(
            engine,
            client,
            KEY,
            history_start=history_start,
            start=start,
            clock=aemet.clock,
            sleep=aemet.clock.sleep,
        )


async def stored_rows(engine: AsyncEngine) -> list[tuple[Any, ...]]:
    o = ObservationRow
    query = select(o.station_id, o.observed_at).order_by(o.station_id, o.observed_at)
    async with engine.connect() as conn:
        return [tuple(row) for row in await conn.execute(query)]


async def ledger(engine: AsyncEngine) -> list[tuple[Any, ...]]:
    m = StationMonth
    query = select(m.station_id, m.month_start, m.checked_until, m.last_success_at).order_by(
        m.station_id, m.month_start
    )
    async with engine.connect() as conn:
        return [tuple(row) for row in await conn.execute(query)]


async def names(engine: AsyncEngine) -> dict[str, str | None]:
    async with engine.connect() as conn:
        rows = await conn.execute(select(Station.station_id, Station.name))
        return {row.station_id: row.name for row in rows}


async def cooldown(engine: AsyncEngine) -> datetime | None:
    async with engine.connect() as conn:
        return await conn.scalar(select(SourceState.upstream_not_before))
