"""Readiness needs the database and its schema at the migrations' head; liveness needs neither."""

import json

import httpx
import psycopg
import pytest

from aemet_antarctic.entrypoints.api.app import create_app
from aemet_antarctic.logging import configure_logging
from tests.api.builders import NO_DATABASE, app_at_now, problem, serving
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
