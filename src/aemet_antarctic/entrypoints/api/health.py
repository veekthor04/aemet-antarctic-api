"""Health checks: liveness says the process can answer; readiness that its database can."""

from typing import Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel

from aemet_antarctic.adapters.db.schema import check_schema
from aemet_antarctic.entrypoints.api.dependencies import Engine, SchemaHead
from aemet_antarctic.entrypoints.api.problems import STORAGE_RESPONSES


async def _no_store(response: Response) -> None:
    """Health answers are never cached (D17)."""
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/health", tags=["health"], dependencies=[Depends(_no_store)])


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


@router.get("/ready", responses=STORAGE_RESPONSES)
async def ready(engine: Engine, head: SchemaHead) -> Readiness:
    """Ready when PostgreSQL answers at the expected schema; checks neither AEMET nor freshness."""
    async with engine.connect() as conn:
        await check_schema(conn, head)
    return Readiness()
