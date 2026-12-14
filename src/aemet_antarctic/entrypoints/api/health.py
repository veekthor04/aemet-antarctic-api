"""Health checks: liveness says the process can answer."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/health", tags=["health"])


class Liveness(BaseModel):
    """The liveness answer: always `ok` while the process can respond."""

    status: Literal["ok"] = "ok"


@router.get("/live")
async def live() -> Liveness:
    """Answer while the process runs; checks no dependency."""
    return Liveness()
