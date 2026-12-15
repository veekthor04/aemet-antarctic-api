"""The async engine: psycopg 3 with bounded waits and a UTC session."""

from datetime import timedelta
from typing import Any, Final

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

CONNECT_TIMEOUT: Final = timedelta(seconds=5)
STATEMENT_TIMEOUT: Final = timedelta(seconds=30)
POOL_WAIT: Final = timedelta(seconds=10)
POOL_SIZE: Final = 5
MAX_OVERFLOW: Final = 10  # connections opened beyond POOL_SIZE under load, closed when returned
# The server probes an idle client after 60 s, then every 10 s, and ends its session after 3 missed
# probes: a vanished machine's sync lock is released in about 90 s, not the usual two hours.
KEEPALIVE_OPTIONS: Final = (
    "-c tcp_keepalives_idle=60 -c tcp_keepalives_interval=10 -c tcp_keepalives_count=3"
)


def new_engine(
    url: str,
    *,
    connect_timeout: timedelta = CONNECT_TIMEOUT,
    statement_timeout: timedelta = STATEMENT_TIMEOUT,
    pool_wait: timedelta = POOL_WAIT,
) -> AsyncEngine:
    """An engine for `url` (`postgresql+psycopg://…`); its sessions run in UTC.

    A UTC session makes `timestamptz` values read back as UTC, whatever the server's zone. Tests
    may shorten the limits; each must be positive in its unit, since zero means no limit.
    """
    seconds = connect_timeout // timedelta(seconds=1)
    milliseconds = statement_timeout // timedelta(milliseconds=1)
    if seconds < 1 or milliseconds < 1 or pool_wait <= timedelta(0):
        raise ValueError("connect timeout >= 1 s, statement timeout >= 1 ms, pool wait > 0")
    engine = create_async_engine(
        url,
        pool_pre_ping=True,  # a restart closes pooled connections; replace them before use
        pool_size=POOL_SIZE,
        max_overflow=MAX_OVERFLOW,
        pool_timeout=pool_wait.total_seconds(),
        connect_args={
            "connect_timeout": seconds,
            "options": f"-c statement_timeout={milliseconds} {KEEPALIVE_OPTIONS}",
        },
    )
    event.listen(engine.sync_engine, "connect", _set_utc_session)
    return engine


def _set_utc_session(dbapi_connection: Any, _record: Any) -> None:
    """Put each new connection in UTC.

    A SET after connecting, not a startup option: libpq applies `PGTZ` from the environment after
    the startup options, so only this wins whatever the process's environment holds.
    """
    # Outside a transaction, so the pool's rollback on check-in can't undo it (SQLAlchemy's recipe).
    autocommit = dbapi_connection.autocommit
    dbapi_connection.autocommit = True
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("SET TIME ZONE 'UTC'")
    finally:
        cursor.close()
        dbapi_connection.autocommit = autocommit
