"""The API tests' database, an emptied store and a client for the app over it."""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncEngine

from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.adapters.db.models import ObservationRow, Station, StationMonth
from tests.api.builders import app_at_now, serving
from tests.helpers import Postgres, api_settings, migrated_database


@pytest.fixture(scope="session")
def api_database(postgres: Postgres) -> str:
    return migrated_database(postgres, "api")


@pytest.fixture
async def store(api_database: str) -> AsyncIterator[AsyncEngine]:
    """The API's database, emptied of every reading, name and ledger row first."""
    engine = new_engine(api_database)
    try:
        async with engine.begin() as conn:
            await conn.execute(delete(ObservationRow))
            await conn.execute(delete(StationMonth))
            await conn.execute(update(Station).values(name=None))
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def app(api_database: str) -> FastAPI:
    """The app with `now` fixed and history from 2025-01."""
    return app_at_now(api_settings(api_database))


@pytest.fixture
async def client(store: AsyncEngine, app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A client for the app, its lifespan running."""
    async with serving(app) as client:
        yield client
