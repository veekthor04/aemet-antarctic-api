"""The HTTP contract every response keeps: request IDs, one JSON log line, cache rules, problems."""

import contextlib
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import anyio
import httpx
import psycopg
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from aemet_antarctic.adapters.aemet.client import MonthFetch
from aemet_antarctic.adapters.db.engine import POOL_SIZE, new_engine
from aemet_antarctic.adapters.db.reads import read_ledgers
from aemet_antarctic.core.local_time import TimeRange
from aemet_antarctic.core.observations import MonthWindow, StationId
from aemet_antarctic.entrypoints.api import measurements
from aemet_antarctic.logging import JsonFormatter
from tests.api.builders import (
    PATH,
    SLOWEST_CLOSE,
    app_at_now,
    connections_in_use,
    problem,
    save,
    serving,
)
from tests.helpers import Postgres, api_settings

pytestmark = pytest.mark.anyio

OK_QUERY = f"{PATH}?station=89070&start=2025-10-26T00:00:00Z&end=2025-10-27T00:00:00Z"
INVALID_QUERY = f"{PATH}?station=89999&start=2025-10-26T00:00:00Z&end=2025-10-27T00:00:00Z"
NOT_READY_QUERY = f"{PATH}?station=89064&start=2025-03-01T00:00:00Z&end=2025-03-02T00:00:00Z"
GENERATED_ID = re.compile(r"[0-9a-f]{32}")
PASSWORD = "pw-not-for-logs-7f3a"  # noqa: S105  # made up, for a closed port
# Nothing listens on port 1; the password is distinctive, so finding it anywhere is a leak.
CLOSED_PORT = f"postgresql+psycopg://reader:{PASSWORD}@127.0.0.1:1/store"


async def secret_failure() -> None:
    raise RuntimeError("secret detail")


@pytest.fixture
def app(api_database: str) -> FastAPI:
    """The app with `now` fixed, plus a route that fails unexpectedly (this test app only)."""
    app = app_at_now(api_settings(api_database))
    app.add_api_route("/boom", secret_failure, include_in_schema=False)
    return app


@pytest.fixture
async def stored(store: AsyncEngine) -> AsyncEngine:
    """A store where Gabriel de Castilla's October 2025 was checked and held no readings."""
    empty = MonthFetch((), {}, frozenset({StationId.GABRIEL_DE_CASTILLA}), None)
    await save(store, empty, MonthWindow.of(2025, 10))
    return store


@pytest.fixture
async def closed_port_client() -> AsyncIterator[httpx.AsyncClient]:
    async with serving(app_at_now(api_settings(CLOSED_PORT))) as client:
        yield client


def log_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    """Every captured record as the JSON line the app's logging writes."""
    formatter = JsonFormatter()
    lines = [formatter.format(record) for record in caplog.records]
    assert all("\n" not in line for line in lines)
    return [json.loads(line) for line in lines]


def request_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [line for line in log_lines(caplog) if line["message"] == "request"]


@pytest.mark.usefixtures("stored")
@pytest.mark.parametrize(
    ("sent", "echoed"),
    [
        (None, False),
        ("abc-123", True),
        ("a" * 65, False),
        ("a b", False),
        ("a\nb", False),
    ],
    ids=["none", "valid", "too long", "space", "newline"],
)
async def test_every_response_carries_a_request_id(
    client: httpx.AsyncClient, sent: str | None, echoed: bool
) -> None:
    headers = {} if sent is None else {"X-Request-ID": sent}
    requests = [
        ("GET", OK_QUERY, 200),
        ("GET", INVALID_QUERY, 422),
        ("GET", "/nope", 404),
        ("POST", PATH, 405),
        ("GET", "/boom", 500),
        ("GET", "/health/live", 200),
    ]

    for method, url, status in requests:
        response = await client.request(method, url, headers=headers)

        assert response.status_code == status, (url, response.text)
        request_id = response.headers["x-request-id"]
        if echoed:
            assert request_id == sent
        else:
            assert GENERATED_ID.fullmatch(request_id), request_id
        if status >= 400:
            assert response.json()["request_id"] == request_id


@pytest.mark.usefixtures("stored")
async def test_each_request_logs_one_json_line(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    ok = await client.get(OK_QUERY)
    invalid = await client.get(INVALID_QUERY)

    first, second = request_lines(caplog)
    assert first["level"] == second["level"] == "INFO"
    assert first["request_id"] == ok.headers["x-request-id"]
    assert (first["method"], first["path"], first["status"]) == ("GET", PATH, 200)
    assert first["query"] == OK_QUERY.split("?", 1)[1]
    assert isinstance(first["duration_ms"], float | int)
    assert first["duration_ms"] >= 0
    assert "code" not in first
    assert second["request_id"] == invalid.headers["x-request-id"]
    assert (second["status"], second["code"]) == (422, "invalid_input")
    assert not [r for r in caplog.records if r.name.startswith("uvicorn")]


@pytest.mark.usefixtures("stored")
async def test_success_is_cacheable_and_everything_else_is_not(
    client: httpx.AsyncClient,
) -> None:
    ok = await client.get(OK_QUERY)

    assert ok.status_code == 200, ok.text
    assert ok.headers["cache-control"] == "public, max-age=300"
    assert ok.headers["vary"] == "Accept-Encoding"
    problem(await client.get(INVALID_QUERY), 422, "invalid_input")
    problem(await client.get(NOT_READY_QUERY), 503, "data_not_ready")
    for health in ("/health/live", "/health/ready"):
        response = await client.get(health)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"


def assert_nothing_leaks(response: httpx.Response) -> None:
    exposed = response.text + str(response.headers)
    internals = (PASSWORD, "127.0.0.1", "reader", "SELECT", "pg_sleep", "psycopg", "Operational")
    for internal in (*internals, "Programming", "UndefinedColumn", "Traceback"):
        assert internal not in exposed, internal


async def test_database_failure_is_storage_unavailable(
    closed_port_client: httpx.AsyncClient,
    app: FastAPI,
    client: httpx.AsyncClient,
    api_database: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    refused = await closed_port_client.get(NOT_READY_QUERY)
    invalid = await closed_port_client.get(INVALID_QUERY)

    async def slow_read(conn: AsyncConnection, *_: object) -> None:
        await conn.execute(select(func.pg_sleep(1)))

    monkeypatch.setattr(measurements, "read_ledgers", slow_read)
    await app.state.engine.dispose()
    app.state.engine = new_engine(api_database, statement_timeout=timedelta(milliseconds=1))
    timed_out = await client.get(NOT_READY_QUERY)

    async def broken_read(*_: object) -> None:
        cause = psycopg.errors.UndefinedColumn('column "nope" does not exist')
        raise ProgrammingError("SELECT nope FROM station_month", {}, cause)

    monkeypatch.setattr(measurements, "read_ledgers", broken_read)
    bug = await client.get(NOT_READY_QUERY)

    for response in (refused, timed_out):
        problem(response, 503, "storage_unavailable")
        assert response.headers["retry-after"] == "5"
        assert_nothing_leaks(response)
        [error] = [
            line
            for line in log_lines(caplog)
            if line["level"] == "ERROR"
            and line.get("request_id") == response.headers["x-request-id"]
        ]
        assert "OperationalError" in error["exc_info"]
    problem(invalid, 422, "invalid_input")
    problem(bug, 500, "internal_error")
    assert "retry-after" not in bug.headers
    assert_nothing_leaks(bug)
    assert all(PASSWORD not in json.dumps(line) for line in log_lines(caplog))


@pytest.mark.usefixtures("stored")
async def test_silent_database_is_storage_unavailable_until_it_answers_again(
    app: FastAPI,
    client: httpx.AsyncClient,
    postgres: Postgres,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deadline = timedelta(seconds=1)
    monkeypatch.setattr(measurements, "READ_DEADLINE", deadline)

    async with contextlib.AsyncExitStack() as silence:

        async def read_after_freezing(
            conn: AsyncConnection, stations: Sequence[StationId], time_range: TimeRange
        ) -> Mapping[StationId, Mapping[datetime, datetime]]:
            await conn.scalar(select(1))  # it has answered on this connection, then goes silent
            silence.enter_context(postgres.frozen())
            return await read_ledgers(conn, stations, time_range)

        with monkeypatch.context() as patch:
            patch.setattr(measurements, "read_ledgers", read_after_freezing)
            with anyio.move_on_after((deadline + SLOWEST_CLOSE).total_seconds()) as bound:
                silent = await client.get(OK_QUERY)

    assert not bound.cancel_called, "the request outlived its deadline"
    problem(silent, 503, "storage_unavailable")
    assert silent.headers["retry-after"] == "5"
    assert_nothing_leaks(silent)
    [error] = [line for line in log_lines(caplog) if line["level"] == "ERROR"]
    assert error["request_id"] == silent.headers["x-request-id"]
    assert "TimeoutError" in error["exc_info"]
    assert connections_in_use(app) == 0
    again = await client.get(OK_QUERY)
    assert again.status_code == 200, again.text
    assert connections_in_use(app) == 0


@pytest.mark.usefixtures("stored")
async def test_one_deadline_covers_all_of_a_requests_reads(
    app: FastAPI, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Three reads of 0.4 s: each ends well inside the deadline, together they pass it.
    monkeypatch.setattr(measurements, "READ_DEADLINE", timedelta(seconds=1))

    def slowed[**P, R](read: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        async def slow_read(*args: P.args, **kwargs: P.kwargs) -> R:
            await anyio.sleep(0.4)
            return await read(*args, **kwargs)

        return slow_read

    for name in ("read_ledgers", "read_names", "read_observations"):
        monkeypatch.setattr(measurements, name, slowed(getattr(measurements, name)))

    response = await client.get(OK_QUERY)

    problem(response, 503, "storage_unavailable")
    assert connections_in_use(app) == 0


@pytest.mark.usefixtures("stored")
async def test_first_request_after_a_database_restart_succeeds(
    app: FastAPI, client: httpx.AsyncClient, postgres: Postgres
) -> None:
    async with contextlib.AsyncExitStack() as held:
        for _ in range(POOL_SIZE):
            await held.enter_async_context(app.state.engine.connect())

    with psycopg.connect(postgres.dsn("postgres"), autocommit=True) as admin:
        closed = admin.execute(
            "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE datname = 'api'"
        ).fetchall()
    assert len(closed) >= POOL_SIZE
    assert all(ended for (ended,) in closed), closed

    for _ in range(POOL_SIZE):
        response = await client.get(OK_QUERY)
        assert response.status_code == 200, response.text


async def test_unexpected_error_is_a_generic_500(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    response = await client.get("/boom")

    body = problem(response, 500, "internal_error")
    assert body["detail"] == "unexpected error; quote the request_id when reporting it"
    assert "secret detail" not in response.text
    assert "Traceback" not in response.text
    [error] = [line for line in log_lines(caplog) if line["level"] == "ERROR"]
    assert error["request_id"] == response.headers["x-request-id"]
    assert "RuntimeError: secret detail" in error["exc_info"]
    assert "Traceback" in error["exc_info"]


async def test_unknown_route_and_method_are_problems(client: httpx.AsyncClient) -> None:
    missing = await client.get("/nope")
    wrong_method = await client.post(PATH)

    problem(missing, 404, "not_found")
    problem(wrong_method, 405, "method_not_allowed")
    assert wrong_method.headers["allow"] == "GET"


async def test_openapi_lists_only_the_data_route(client: httpx.AsyncClient) -> None:
    document = (await client.get("/openapi.json")).json()

    # The health routes serve Docker and operators; `test_health.py` shows they still answer.
    assert list(document["paths"]) == ["/v1/measurements"]


async def test_openapi_documents_every_problem(client: httpx.AsyncClient) -> None:
    document = (await client.get("/openapi.json")).json()

    responses = document["paths"]["/v1/measurements"]["get"]["responses"]
    assert "invalid_input" in responses["422"]["description"]
    assert "unsupported_range" in responses["422"]["description"]
    assert "internal_error" in responses["500"]["description"]
    assert "data_not_ready" in responses["503"]["description"]
    assert "storage_unavailable" in responses["503"]["description"]
    for status in ("422", "500", "503"):
        assert list(responses[status]["content"]) == ["application/problem+json"]
        schema = responses[status]["content"]["application/problem+json"]["schema"]
        assert schema["title"] == "Problem"
        assert {"type", "title", "status", "detail", "code"} <= schema["properties"].keys()
        assert "request_id" in schema["required"]
