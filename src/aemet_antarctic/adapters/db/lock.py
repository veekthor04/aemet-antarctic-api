"""The sync's session lock: one PostgreSQL advisory lock, held by one connection for a whole run."""

import contextlib
from collections.abc import AsyncIterator
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

SYNC_LOCK_KEY: Final = 8906489070  # any fixed bigint; only the sync takes advisory locks


@contextlib.asynccontextmanager
async def session_lock(engine: AsyncEngine) -> AsyncIterator[AsyncConnection | None]:
    """The connection holding the sync's lock, or `None` when another session holds it.

    The connection is closed afterwards, never returned to the pool: closing its session is what
    releases the lock, even when the session is broken.
    """
    async with engine.connect() as conn:
        try:
            async with conn.begin():  # a session lock outlives the transaction that takes it
                locked = await conn.scalar(select(func.pg_try_advisory_lock(SYNC_LOCK_KEY)))
            yield conn if locked else None
        finally:
            await conn.invalidate()


async def check_session(conn: AsyncConnection) -> None:
    """Raise if the lock's session is gone; only a statement finds out.

    A run stops on that error and never uses the connection again: SQLAlchemy would reconnect it,
    to a new session that does not hold the lock.
    """
    async with conn.begin():
        await conn.scalar(select(func.pg_backend_pid()))
