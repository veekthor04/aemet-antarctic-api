"""The API app factory."""

import contextlib
from collections.abc import AsyncIterator

from fastapi import FastAPI

from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.entrypoints.api import health, measurements
from aemet_antarctic.entrypoints.api.problems import add_problem_handlers
from aemet_antarctic.settings import ApiSettings


def create_app(settings: ApiSettings) -> FastAPI:
    """Build the app from the settings it is given; the lifespan opens and closes the engine."""

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.engine = new_engine(settings.database_url.get_secret_value())
        try:
            yield
        finally:
            await app.state.engine.dispose()

    app = FastAPI(title="AEMET Antarctic API", lifespan=lifespan)
    app.state.settings = settings
    app.include_router(health.router)
    app.include_router(measurements.router)
    add_problem_handlers(app)
    return app
