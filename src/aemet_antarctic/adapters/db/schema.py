"""The schema's revision: the head the migrations reach, and whether the database is at it."""

from typing import Final

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncConnection

MIGRATIONS: Final = "aemet_antarctic.adapters.db:migrations"  # as `alembic.ini` names them


class SchemaNotReadyError(Exception):
    """The database's schema is not at the migrations' head."""


def migrations_head() -> str:
    """The revision `alembic upgrade head` leaves the database at; read from the package."""
    config = Config()
    config.set_main_option("script_location", MIGRATIONS)
    head = ScriptDirectory.from_config(config).get_current_head()
    if head is None:
        raise SchemaNotReadyError("the package holds no migrations")
    return head


async def check_schema(conn: AsyncConnection, head: str) -> None:
    """Raise `SchemaNotReadyError` unless `head` is the database's one and only revision.

    Alembic's own reading: no version table, an empty one or a second head are all not ready.
    """
    heads = await conn.run_sync(lambda sync: MigrationContext.configure(sync).get_current_heads())
    if heads != (head,):
        raise SchemaNotReadyError("schema not at the expected revision")
