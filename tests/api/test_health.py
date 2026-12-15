"""Readiness needs the database and its schema at the migrations' head; liveness needs neither."""

import contextlib
import json
import time
from datetime import timedelta

import anyio
import httpx
import psycopg
import pytest
from sqlalchemy.ext.asyncio import AsyncConnection

from aemet_antarctic.adapters.db.schema import check_schema
from aemet_antarctic.entrypoints.api import health
from aemet_antarctic.entrypoints.api.app import create_app
from aemet_antarctic.logging import configure_logging
from tests.api.builders import (
    NO_DATABASE,
    SLOWEST_CLOSE,
    app_at_now,
    connections_in_use,
    problem,
    serving,
)
from tests.helpers import Postgres, api_settings, run_alembic

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="module")
def unmigrated_database(postgres: Postgres) -> str:
    """A database with no `alembic_version` table at all."""
    return postgres.new_database("unmigrated")


@pytest.fixture(scope="module")
def downgraded_database(postgres: Postgres) -> str:
    """A database migrated and then taken back to no revision: an empty `alembic_version`."""
    url = postgres.new_database("downgraded")
    for command in (("upgrade", "head"), ("downgrade", "base")):
        result = run_alembic(url, *command)
        assert result.returncode == 0, result.stderr
    return url


@pytest.fixture(scope="module")
def two_heads_database(postgres: Postgres) -> str:
    """A database at our head and stamped with a second, foreign head as well."""
    url = postgres.new_database("two_heads")
    result = run_alembic(url, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    with psycopg.connect(postgres.dsn("two_heads"), autocommit=True) as conn:
        conn.execute("INSERT INTO alembic_version (version_num) VALUES ('foreign')")
    return url


@pytest.fixture(scope="module")
def stale_database(postgres: Postgres) -> str:
    """A database holding exactly one revision, which isn't the head."""
    url = postgres.new_database("stale")
    result = run_alembic(url, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    with psycopg.connect(postgres.dsn("stale"), autocommit=True) as conn:
        conn.execute("UPDATE alembic_version SET version_num = 'stale'")
    return url


async def ready(database_url: str) -> tuple[int, dict[str, object]]:
    async with serving(app_at_now(api_settings(database_url))) as client:
        response = await client.get("/health/ready")
    if response.status_code == 200:
        assert response.headers["cache-control"] == "no-store"
        return 200, response.json()
    return 503, problem(response, 503, "storage_unavailable")


async def test_readiness_needs_the_database_and_its_schema(
    api_database: str,
    unmigrated_database: str,
    downgraded_database: str,
    two_heads_database: str,
    stale_database: str,
) -> None:
    assert await ready(api_database) == (200, {"status": "ready"})
    for database in (
        unmigrated_database,
        downgraded_database,
        two_heads_database,
        stale_database,
    ):
        status, body = await ready(database)
        assert status == 503
        assert body["detail"] == "schema not at the expected revision"
    status, body = await ready(NO_DATABASE)
    assert status == 503
    assert isinstance(body["detail"], str)
    assert body["detail"].startswith("database unreachable")
    async with serving(app_at_now(api_settings(NO_DATABASE))) as client:
        live = await client.get("/health/live")
    assert live.status_code == 200


async def test_silent_database_is_not_ready_and_leaves_liveness_alone(
    api_database: str, postgres: Postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    deadline = timedelta(seconds=1)
    monkeypatch.setattr(health, "READY_DEADLINE", deadline)
    app = app_at_now(api_settings(api_database))
    answers: list[httpx.Response] = []

    async with serving(app) as client:

        async def ask_ready() -> None:
            answers.append(await client.get("/health/ready"))

        await ask_ready()  # leaves a connection in the pool that has answered before
        with (
            postgres.frozen(),
            anyio.move_on_after((deadline + SLOWEST_CLOSE).total_seconds()) as bound,
        ):
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(ask_ready)
                await anyio.wait_all_tasks_blocked()
                started = time.monotonic()
                with anyio.fail_after(0.5):
                    live = await client.get("/health/live")
                live_took = time.monotonic() - started  # a blocked process can't be cancelled
                answered_before_live = len(answers)
        in_use = connections_in_use(app)
        await ask_ready()

    assert not bound.cancel_called, "readiness outlived its deadline"
    assert (live.status_code, answered_before_live) == (200, 1)
    assert live_took < 0.5, "liveness waited"
    before, silent, after = answers
    assert (before.status_code, after.status_code) == (200, 200)
    problem(silent, 503, "storage_unavailable")
    assert silent.headers["retry-after"] == "5"
    assert in_use == 0


@pytest.mark.parametrize("current", [True, False], ids=["schema current", "schema outdated"])
async def test_database_silent_after_the_schema_check_is_not_ready(
    api_database: str, postgres: Postgres, monkeypatch: pytest.MonkeyPatch, current: bool
) -> None:
    deadline = timedelta(seconds=1)
    monkeypatch.setattr(health, "READY_DEADLINE", deadline)
    app = app_at_now(api_settings(api_database))
    answers: list[httpx.Response] = []
    answered = anyio.Event()

    async with serving(app) as client, anyio.create_task_group() as tasks:
        if not current:
            app.state.schema_head = "another"
        # Leaving the block thaws the server, so a request that would wait for ever still ends.
        with contextlib.ExitStack() as silence:

            async def check_then_freeze(conn: AsyncConnection, head: str) -> None:
                try:
                    await check_schema(conn, head)
                finally:  # only the end of the transaction is still to be answered
                    silence.enter_context(postgres.frozen())

            monkeypatch.setattr(health, "check_schema", check_then_freeze)

            async def ask_ready() -> None:
                answers.append(await client.get("/health/ready"))
                answered.set()

            tasks.start_soon(ask_ready)
            with anyio.move_on_after((deadline + SLOWEST_CLOSE).total_seconds()) as bound:
                await answered.wait()
            in_use = connections_in_use(app)

    assert not bound.cancel_called, "readiness outlived its deadline"
    [silent] = answers
    detail = problem(silent, 503, "storage_unavailable")["detail"]
    assert detail.startswith("database unreachable")
    assert in_use == 0


async def test_live_returns_ok() -> None:
    app = create_app(api_settings("postgresql+psycopg://unused"))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", trust_env=False
    ) as client:
        response = await client.get("/health/live")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})


@pytest.mark.usefixtures("restored_root_logger")
async def test_readiness_logs_no_alembic_setup_lines(
    api_database: str, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("INFO")

    assert await ready(api_database) == (200, {"status": "ready"})

    loggers = [json.loads(line)["logger"] for line in capsys.readouterr().out.splitlines()]
    assert loggers  # the request line, at least
    assert not [name for name in loggers if name.startswith("alembic")]
