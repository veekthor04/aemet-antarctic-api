"""The API app factory."""

import contextlib
from collections.abc import AsyncIterator

from fastapi import FastAPI

from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.adapters.db.schema import migrations_head
from aemet_antarctic.entrypoints.api import health, measurements
from aemet_antarctic.entrypoints.api.middleware import RequestMiddleware
from aemet_antarctic.entrypoints.api.problems import add_problem_handlers, unexpected_error
from aemet_antarctic.settings import ApiSettings


def create_app(settings: ApiSettings) -> FastAPI:
    """Build the app from the settings it is given; the lifespan opens and closes the engine and
    reads the migrations' head once."""

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.schema_head = migrations_head()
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
    app.add_middleware(RequestMiddleware, unexpected_error=unexpected_error)
    return app
