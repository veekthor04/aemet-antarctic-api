"""RFC 9457 problem responses: one handler per exception type, each with a stable `code`."""

from datetime import datetime
from http import HTTPStatus
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pydantic_core import ErrorDetails

from aemet_antarctic.core.coverage import DataNotReadyError, UnsupportedRangeError
from aemet_antarctic.core.local_time import EmptyRangeError, to_madrid


class Problem(BaseModel):
    """An RFC 9457 problem body; `supported` and `windows` appear only with their codes."""

    type: str = "about:blank"
    title: str
    status: int
    detail: str
    code: str
    supported: dict[str, str] | None = None
    windows: list[dict[str, str]] | None = None


_PROBLEM_CONTENT: Final = {"application/problem+json": {"schema": Problem.model_json_schema()}}
# The OpenAPI entries for a route's problem responses, declared with `responses=`.
PROBLEM_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    422: {"description": "invalid_input or unsupported_range", "content": _PROBLEM_CONTENT},
    503: {"description": "data_not_ready", "content": _PROBLEM_CONTENT},
}


def add_problem_handlers(app: FastAPI) -> None:
    """Map each exception the API expects to its problem response."""

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, error: RequestValidationError) -> JSONResponse:
        detail = "; ".join(_describe(problem) for problem in error.errors())
        return _problem(422, "invalid_input", detail)

    # The query model turns every other time input error into a validation error on its parameter.
    @app.exception_handler(EmptyRangeError)
    async def empty_range(_request: Request, error: EmptyRangeError) -> JSONResponse:
        detail = f"end: {_madrid(error.end)} does not follow start {_madrid(error.start)}"
        return _problem(422, "invalid_input", detail)

    @app.exception_handler(UnsupportedRangeError)
    async def unsupported_range(_request: Request, error: UnsupportedRangeError) -> JSONResponse:
        supported = {"start": _madrid(error.start), "end": _madrid(error.end)}
        detail = f"{error}; the supported range is {supported['start']} to {supported['end']}"
        return _problem(422, "unsupported_range", detail, supported=supported)

    @app.exception_handler(DataNotReadyError)
    async def data_not_ready(_request: Request, error: DataNotReadyError) -> JSONResponse:
        windows = [
            {"station_id": w.station_id, "start": _madrid(w.start), "end": _madrid(w.end)}
            for w in error.windows
        ]
        return _problem(503, "data_not_ready", str(error), windows=windows)


def _describe(problem: ErrorDetails) -> str:
    """`parameter: rule` for one pydantic error on a query parameter."""
    parameter = problem["loc"][1] if len(problem["loc"]) > 1 else problem["loc"][0]
    if problem["type"] == "extra_forbidden":
        return f"{parameter}: unknown parameter"
    return f"{parameter}: {str(problem['msg']).removeprefix('Value error, ')}"


def _madrid(instant: datetime) -> str:
    return to_madrid(instant).isoformat()


def _problem(status: int, code: str, detail: str, **extra: Any) -> JSONResponse:
    # With `type` about:blank, RFC 9457 wants the status phrase as `title`; `code` tells them apart.
    title = HTTPStatus(status).phrase
    body = Problem(title=title, status=status, detail=detail, code=code, **extra)
    return JSONResponse(
        body.model_dump(exclude_none=True),
        status_code=status,
        media_type="application/problem+json",
    )
