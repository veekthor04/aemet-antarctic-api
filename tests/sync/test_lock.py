"""One sync at a time: the session lock, and the session rules a run keeps while it holds it."""

from datetime import UTC, datetime

import httpx
import psycopg
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.adapters.db.lock import SYNC_LOCK_KEY, session_lock
from aemet_antarctic.entrypoints.sync import Ended, main
from tests.helpers import Postgres, clear_environment
from tests.sync.builders import (
    KEY,
    NO_DATA,
    Clock,
    FakeAemet,
    ledger,
    new_store,
    ok,
    run,
    success_envelope,
)
from tests.unit.aemet.builders import body, row


def dsn(database_url: str) -> str:
    return database_url.replace("postgresql+psycopg://", "postgresql://", 1)


async def lock_is_free(database_url: str) -> bool:
    """Whether a session outside the engine's pool can take the sync's lock (released at once)."""
    async with await psycopg.AsyncConnection.connect(dsn(database_url), autocommit=True) as other:
        cursor = await other.execute("SELECT pg_try_advisory_lock(%s)", (SYNC_LOCK_KEY,))
        row = await cursor.fetchone()
        assert row is not None
        return bool(row[0])


@pytest.mark.anyio
async def test_lock_is_exclusive_and_released_on_exit(database_url: str) -> None:
    engine = new_engine(database_url)
    try:
        async with session_lock(engine) as first:
            async with session_lock(engine) as second:
                held_twice = second is not None
            held_once = first is not None
        free_after = await lock_is_free(database_url)
    finally:
        await engine.dispose()

    assert (held_once, held_twice, free_after) == (True, False, True)


async def fail_while_holding(engine: AsyncEngine) -> None:
    async with session_lock(engine) as conn:
        assert conn is not None
        raise RuntimeError("boom")


@pytest.mark.anyio
async def test_lock_is_released_when_the_body_fails(database_url: str) -> None:
    engine = new_engine(database_url)
    try:
        with pytest.raises(RuntimeError, match="boom"):
            await fail_while_holding(engine)
        free_after = await lock_is_free(database_url)
    finally:
        await engine.dispose()

    assert free_after


HOLDER = (
    "FROM pg_locks l JOIN pg_stat_activity a USING (pid)"
    " WHERE l.locktype = 'advisory' AND l.granted AND a.datname = current_database()"
)


async def on_holder(database_url: str, query: str) -> list[object]:
    """Run `SELECT <query> FROM <the lock holder's session>` from another session."""
    async with await psycopg.AsyncConnection.connect(dsn(database_url), autocommit=True) as other:
        cursor = await other.execute(f"SELECT {query} {HOLDER}")  # test constants only
        return [row[0] for row in await cursor.fetchall()]


@pytest.mark.anyio
async def test_lock_and_session_rules(postgres: Postgres, caplog: pytest.LogCaptureFixture) -> None:
    url = new_store(postgres)
    engine = new_engine(url)
    aemet = FakeAemet(Clock())
    states: list[object] = []

    async def checked(answer: httpx.Response) -> httpx.Response:
        states.extend(await on_holder(url, "a.state"))
        return answer

    async def november_envelope(request: httpx.Request) -> httpx.Response:
        return await checked(success_envelope("2025-11"))

    async def november_download(request: httpx.Request) -> httpx.Response:
        return await checked(ok(body(row("89064", "2025-11-15T11:00:00Z"))))

    async def october_envelope_then_lost_session(request: httpx.Request) -> httpx.Response:
        answer = await checked(NO_DATA)
        await on_holder(url, "pg_terminate_backend(a.pid)")
        return answer

    aemet.envelopes = {
        "2025-11": [november_envelope],
        "2025-10": [october_envelope_then_lost_session],
    }
    aemet.downloads = {"2025-11": november_download}
    try:
        async with await psycopg.AsyncConnection.connect(dsn(url), autocommit=True) as other:
            await other.execute("SELECT pg_advisory_lock(%s)", (SYNC_LOCK_KEY,))
            while_held = await run(engine, aemet)
        summary = await run(engine, aemet)
        rows = await ledger(engine)
    finally:
        await engine.dispose()

    assert while_held is None
    assert aemet.months == ["2025-11", "2025-10"]
    assert states == ["idle", "idle", "idle"]
    assert summary is not None
    assert (summary.ended, summary.exit_status, summary.checked) == (Ended.ABORTED, 1, 1)
    assert [(station, month) for station, month, *_ in rows] == [
        ("89064", datetime(2025, 11, 1, tzinfo=UTC)),
        ("89070", datetime(2025, 11, 1, tzinfo=UTC)),
    ]
    assert any(getattr(record, "ended", None) == "aborted" for record in caplog.records)


@pytest.mark.anyio
async def test_no_retry_is_sent_after_the_session_is_lost(postgres: Postgres) -> None:
    url = new_store(postgres)
    engine = new_engine(url)
    aemet = FakeAemet(Clock())

    async def unavailable_and_lost_session(request: httpx.Request) -> httpx.Response:
        await on_holder(url, "pg_terminate_backend(a.pid)")
        return httpx.Response(503)

    aemet.envelopes = {"2025-11": [unavailable_and_lost_session]}
    try:
        summary = await run(engine, aemet)
    finally:
        await engine.dispose()

    assert aemet.months == ["2025-11"]
    assert summary is not None
    assert (summary.ended, summary.exit_status) == (Ended.ABORTED, 1)


@pytest.mark.anyio
async def test_no_retry_is_sent_when_the_session_is_lost_during_a_backoff(
    postgres: Postgres,
) -> None:
    url = new_store(postgres)
    engine = new_engine(url)

    async def lose_session() -> None:
        await on_holder(url, "pg_terminate_backend(a.pid)")

    aemet = FakeAemet(Clock(on_sleep=lose_session))
    aemet.envelopes = {"2025-11": [httpx.Response(503)]}
    try:
        summary = await run(engine, aemet)
    finally:
        await engine.dispose()

    assert aemet.clock.sleeps  # the session was lost while waiting to retry
    assert aemet.months == ["2025-11"]
    assert summary is not None
    assert (summary.ended, summary.exit_status) == (Ended.ABORTED, 1)


def test_main_does_nothing_while_another_sync_holds_the_lock(
    postgres: Postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = new_store(postgres)
    clear_environment(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("AEMET_API_KEY", KEY)

    with psycopg.connect(dsn(url), autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (SYNC_LOCK_KEY,))
        exit_status = main(["once"])

    assert exit_status == 0
