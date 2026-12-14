"""Liveness: the process can answer."""

import httpx
import pytest

from aemet_antarctic.entrypoints.api.app import create_app
from tests.helpers import api_settings


@pytest.mark.anyio
async def test_live_returns_ok() -> None:
    app = create_app(api_settings("postgresql+psycopg://unused"))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", trust_env=False
    ) as client:
        response = await client.get("/health/live")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})
