"""Liveness: the process can answer."""

import httpx
import pytest

from aemet_antarctic.entrypoints.api.app import create_app
from aemet_antarctic.settings import ApiSettings, LogLevel


@pytest.mark.anyio
async def test_live_returns_ok() -> None:
    app = create_app(ApiSettings(log_level=LogLevel.INFO))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", trust_env=False
    ) as client:
        response = await client.get("/health/live")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})
