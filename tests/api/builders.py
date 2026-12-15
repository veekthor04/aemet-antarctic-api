"""Plain helpers shared by the API tests: the fixed clock, saving a month, serving, problems."""

import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import AsyncAdaptedQueuePool

from aemet_antarctic.adapters.aemet.client import MonthFetch
from aemet_antarctic.adapters.db.store import save_month
from aemet_antarctic.core.observations import MonthWindow
from aemet_antarctic.entrypoints.api.app import create_app
from aemet_antarctic.entrypoints.api.dependencies import get_now
from aemet_antarctic.settings import ApiSettings

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
PATH = "/v1/measurements"
# Nothing listens on port 1: any connection attempt fails, so a 422 proves none was made.
NO_DATABASE = "postgresql+psycopg://test:test@127.0.0.1:1/none"
# How long after a deadline the answer may come: psycopg first tries to cancel the query on the
# silent server, then closes the connection.
SLOWEST_CLOSE = timedelta(seconds=15)


async def save(
    engine: AsyncEngine,
    fetch: MonthFetch,
    window: MonthWindow,
    checked_until: datetime | None = None,
) -> None:
    """Commit a month and its coverage, checked to the window's end unless told otherwise."""
    async with engine.begin() as conn:
        await save_month(conn, window, fetch, checked_until=checked_until or window.end, now=NOW)


def app_at_now(settings: ApiSettings) -> FastAPI:
    """The app for `settings` with `now` fixed at `NOW`."""
    app = create_app(settings)
    app.dependency_overrides[get_now] = lambda: NOW
    return app


@contextlib.asynccontextmanager
async def serving(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A client for the app, its lifespan running."""
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
            trust_env=False,
        ) as client,
    ):
        yield client


def connections_in_use(app: FastAPI) -> int:
    """How many connections the app's pool has handed out and not got back."""
    pool = app.state.engine.pool
    assert isinstance(pool, AsyncAdaptedQueuePool)
    return pool.checkedout()


def window(station_id: str, start: str, end: str) -> dict[str, str]:
    return {"station_id": station_id, "start": start, "end": end}


TITLES = {
    404: "Not Found",
    405: "Method Not Allowed",
    422: "Unprocessable Content",
    500: "Internal Server Error",
    503: "Service Unavailable",
}


def problem(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    """The problem body, after checking its status, media type, code, request ID and cache rule."""
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert (body["status"], body["code"], body["type"]) == (status, code, "about:blank")
    assert body["title"] == TITLES[status]
    assert body["request_id"] == response.headers["x-request-id"]
    assert response.headers["cache-control"] == "no-store"
    return body
