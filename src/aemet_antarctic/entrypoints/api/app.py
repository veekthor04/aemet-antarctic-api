"""The API app factory."""

from fastapi import FastAPI

from aemet_antarctic.entrypoints.api import health
from aemet_antarctic.settings import ApiSettings


def create_app(settings: ApiSettings) -> FastAPI:
    """Build the app from the settings it is given; later areas read them in the lifespan."""
    app = FastAPI(title="AEMET Antarctic API")
    app.include_router(health.router)
    return app
