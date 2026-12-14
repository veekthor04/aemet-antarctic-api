"""The API entrypoint reads the settings once and serves the app on port 8000."""

from dataclasses import dataclass

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from aemet_antarctic.entrypoints.api.__main__ import main
from tests.helpers import clear_environment


@dataclass(frozen=True, slots=True)
class ServerStart:
    """What `main` asked uvicorn to serve."""

    app: FastAPI
    host: str
    port: int
    log_level: str


@pytest.mark.anyio
async def test_main_serves_app_with_log_level_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_environment(monkeypatch)
    monkeypatch.setenv("LOG_LEVEL", "Warning")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:password@db:5432/store")
    starts: list[ServerStart] = []

    def record_start(app: FastAPI, *, host: str, port: int, log_level: str) -> None:
        starts.append(ServerStart(app, host, port, log_level))

    monkeypatch.setattr(uvicorn, "run", record_start)

    main()

    [start] = starts
    assert (start.port, start.log_level) == (8000, "warning")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=start.app), base_url="http://test", trust_env=False
    ) as client:
        assert (await client.get("/health/live")).status_code == 200
