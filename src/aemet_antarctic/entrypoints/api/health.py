"""Health checks: liveness says the process can answer; readiness that its database can."""

import asyncio
from datetime import timedelta
from typing import Final, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel

from aemet_antarctic.adapters.db.schema import check_schema
from aemet_antarctic.entrypoints.api.dependencies import Engine, SchemaHead

# PostgreSQL enforces its own statement timeout, so a frozen one would never end the wait.
READY_DEADLINE: Final = timedelta(seconds=5)


async def _no_store(response: Response) -> None:
    """Health answers are never cached: a stored one would hide an outage."""
    response.headers["Cache-Control"] = "no-store"


# Left out of the API document: these routes serve Docker and operators, not callers.
router = APIRouter(prefix="/health", dependencies=[Depends(_no_store)], include_in_schema=False)


class Liveness(BaseModel):
    """The liveness answer: always `ok` while the process can respond."""

    status: Literal["ok"] = "ok"


class Readiness(BaseModel):
    """The readiness answer: the database answers and its schema is at the migrations' head."""

    status: Literal["ready"] = "ready"


@router.get("/live")
async def live() -> Liveness:
    """Answer while the process runs; checks no dependency."""
    return Liveness()


@router.get("/ready")
async def ready(engine: Engine, head: SchemaHead) -> Readiness:
    """Ready when PostgreSQL answers at the expected schema; checks neither AEMET nor freshness."""
    # `begin`, not `connect`: the deadline can end a transaction's own exit, but SQLAlchemy shields
    # the rollback that closing a bare connection sends.
    async with asyncio.timeout(READY_DEADLINE.total_seconds()), engine.begin() as conn:
        await check_schema(conn, head)
    return Readiness()
