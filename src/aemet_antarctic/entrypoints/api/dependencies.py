"""Request dependencies: the settings, the store's engine and the current time."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine

from aemet_antarctic.settings import ApiSettings


async def get_settings(request: Request) -> ApiSettings:
    """The settings `create_app` was given."""
    settings: ApiSettings = request.app.state.settings
    return settings


async def get_engine(request: Request) -> AsyncEngine:
    """The lifespan's engine; a route connects only once its input has passed every check."""
    engine: AsyncEngine = request.app.state.engine
    return engine


async def get_now() -> datetime:
    """The current instant; tests override it to fix the clock."""
    return datetime.now(UTC)


Settings = Annotated[ApiSettings, Depends(get_settings)]
Engine = Annotated[AsyncEngine, Depends(get_engine)]
Now = Annotated[datetime, Depends(get_now)]
