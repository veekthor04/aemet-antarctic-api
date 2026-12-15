"""The engine bounds every wait: connecting, each statement and a pooled connection."""

import contextlib
import socket
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import anyio
import psycopg
import pytest
from sqlalchemy import DateTime, cast, func, literal, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from aemet_antarctic.adapters.db.engine import MAX_OVERFLOW, POOL_SIZE, new_engine

pytestmark = pytest.mark.anyio


@contextlib.contextmanager
def silent_server() -> Iterator[int]:
    """A localhost port that takes connections into its backlog and never answers; the port."""
    with socket.create_server(("127.0.0.1", 0), backlog=8) as server:
        yield server.getsockname()[1]


async def test_statement_timeout_is_enforced(database_url: str) -> None:
    engine = new_engine(database_url, statement_timeout=timedelta(seconds=1))
    try:
        async with engine.connect() as conn:
            with pytest.raises(OperationalError) as failure:
                await conn.execute(select(func.pg_sleep(2)))
    finally:
        await engine.dispose()

    assert isinstance(failure.value.orig, psycopg.errors.QueryCanceled)


async def test_connect_timeout_is_enforced() -> None:
    # libpq waits at least 2 s whatever it is given.
    with silent_server() as port:
        engine = new_engine(
            f"postgresql+psycopg://test:test@127.0.0.1:{port}/test",
            connect_timeout=timedelta(seconds=2),
        )
        try:
            with anyio.move_on_after(6) as deadline, pytest.raises(OperationalError):
                await engine.connect()
        finally:
            await engine.dispose()

    assert not deadline.cancelled_caught, "the connection attempt outlived its timeout"


async def test_pool_wait_is_enforced(database_url: str) -> None:
    engine = new_engine(database_url, pool_wait=timedelta(seconds=1))
    try:
        async with contextlib.AsyncExitStack() as held:
            for _ in range(POOL_SIZE + MAX_OVERFLOW):
                await held.enter_async_context(engine.connect())
            with anyio.move_on_after(5) as deadline, pytest.raises(PoolTimeoutError):
                await engine.connect()
    finally:
        await engine.dispose()

    assert not deadline.cancelled_caught, "the checkout outlived the pool wait"


async def test_sessions_drop_a_vanished_client_in_about_90_seconds(database_url: str) -> None:
    names = ("tcp_keepalives_idle", "tcp_keepalives_interval", "tcp_keepalives_count")
    engine = new_engine(database_url)
    try:
        async with engine.connect() as conn:  # PostgreSQL reads these back from the socket
            row = (await conn.execute(select(*map(func.current_setting, names)))).one()
    finally:
        await engine.dispose()

    assert tuple(row) == ("60", "10", "3")


@pytest.mark.parametrize(
    "limit",
    [
        {"connect_timeout": timedelta(milliseconds=999)},
        {"statement_timeout": timedelta(microseconds=999)},
        {"pool_wait": timedelta(0)},
    ],
    ids=["connect", "statement", "pool"],
)
def test_refuses_a_limit_that_would_mean_none(limit: dict[str, timedelta]) -> None:
    with pytest.raises(ValueError, match="connect timeout >= 1 s"):
        new_engine("postgresql+psycopg://test:test@127.0.0.1/test", **limit)


async def test_session_is_utc_whatever_pgtz_says(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PGTZ", "Pacific/Auckland")  # libpq sends it after the startup options
    written = datetime(2025, 10, 26, 12, 50, tzinfo=UTC)  # 01:50 the next day in Auckland
    engine = new_engine(database_url)
    reads = []
    try:
        for _ in range(2):  # the second checkout follows the pool's rollback of the first
            async with engine.connect() as conn:
                query = select(cast(literal(written), DateTime(timezone=True)))
                reads.append((await conn.execute(query)).scalar_one())
    finally:
        await engine.dispose()

    assert [(read, read.utcoffset()) for read in reads] == [(written, timedelta(0))] * 2
