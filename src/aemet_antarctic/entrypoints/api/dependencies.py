"""Request dependencies: the settings, the store's engine, its schema head and the current time."""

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


async def get_schema_head(request: Request) -> str:
    """The migrations' head revision, read once by the lifespan."""
    head: str = request.app.state.schema_head
    return head


async def get_now() -> datetime:
    """The current instant; tests override it to fix the clock."""
    return datetime.now(UTC)


Settings = Annotated[ApiSettings, Depends(get_settings)]
Engine = Annotated[AsyncEngine, Depends(get_engine)]
SchemaHead = Annotated[str, Depends(get_schema_head)]
Now = Annotated[datetime, Depends(get_now)]
