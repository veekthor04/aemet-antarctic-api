"""The migration command's entrypoint: migrate the database `DATABASE_URL` names, online only."""

import asyncio

from alembic import context
from sqlalchemy import Connection

from aemet_antarctic.adapters.db.engine import new_engine
from aemet_antarctic.adapters.db.models import Base
from aemet_antarctic.settings import MigrationSettings


def _run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def _migrate(url: str) -> None:
    engine = new_engine(url)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run_migrations)
    finally:
        await engine.dispose()


asyncio.run(_migrate(MigrationSettings().database_url.get_secret_value()))
