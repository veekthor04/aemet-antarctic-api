"""The API entrypoint reads the settings once, logs JSON and serves the app on port 8000."""

import logging
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from aemet_antarctic.entrypoints.api.__main__ import main
from aemet_antarctic.logging import JsonFormatter
from tests.helpers import clear_environment


@dataclass(frozen=True, slots=True)
class ServerStart:
    """What `main` asked uvicorn to serve."""

    app: FastAPI
    host: str
    port: int
    log_level: str
    log_config: Any
    access_log: bool


@pytest.mark.anyio
@pytest.mark.usefixtures("restored_root_logger")
async def test_main_serves_app_with_log_level_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_environment(monkeypatch)
    monkeypatch.setenv("LOG_LEVEL", "Warning")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:password@db:5432/store")
    starts: list[ServerStart] = []

    def record_start(
        app: FastAPI, *, host: str, port: int, log_level: str, log_config: Any, access_log: bool
    ) -> None:
        starts.append(ServerStart(app, host, port, log_level, log_config, access_log))

    monkeypatch.setattr(uvicorn, "run", record_start)

    main()

    [start] = starts
    assert (start.port, start.log_level) == (8000, "warning")
    # Uvicorn keeps its hands off logging: its lines go through the JSON handler, no access log.
    assert (start.log_config, start.access_log) == (None, False)
    root = logging.getLogger()
    assert root.level == logging.WARNING
    assert [type(handler.formatter) for handler in root.handlers] == [JsonFormatter]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=start.app), base_url="http://test", trust_env=False
    ) as client:
        assert (await client.get("/health/live")).status_code == 200
