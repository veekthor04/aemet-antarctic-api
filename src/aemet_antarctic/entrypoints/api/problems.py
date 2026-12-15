"""RFC 9457 problem responses: one handler per exception type, each with a stable `code`."""

import logging
from collections.abc import Mapping
from datetime import datetime
from http import HTTPStatus
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pydantic_core import ErrorDetails
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException

from aemet_antarctic.adapters.db.schema import SchemaNotReadyError
from aemet_antarctic.core.coverage import DataNotReadyError, UnsupportedRangeError
from aemet_antarctic.core.local_time import EmptyRangeError, to_madrid
from aemet_antarctic.entrypoints.api.middleware import current_request

STORAGE_DETAIL: Final = "database unreachable or too slow; retry shortly"
STORAGE_RETRY_AFTER: Final = "5"  # seconds: D40's short retry hint
UNEXPECTED_DETAIL: Final = "unexpected error; quote the request_id when reporting it"

log = logging.getLogger(__name__)


class Problem(BaseModel):
    """An RFC 9457 problem body; `supported` and `windows` appear only with their codes."""

    type: str = "about:blank"
    title: str
    status: int
    detail: str
    code: str
    request_id: str
    supported: dict[str, str] | None = None
    windows: list[dict[str, str]] | None = None


_PROBLEM_CONTENT: Final = {"application/problem+json": {"schema": Problem.model_json_schema()}}
# The OpenAPI entries for a route's problem responses, declared with `responses=`.
STORAGE_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    500: {"description": "internal_error", "content": _PROBLEM_CONTENT},
    503: {"description": "storage_unavailable", "content": _PROBLEM_CONTENT},
}
PROBLEM_RESPONSES: Final[dict[int | str, dict[str, Any]]] = STORAGE_RESPONSES | {
    422: {"description": "invalid_input or unsupported_range", "content": _PROBLEM_CONTENT},
    503: {"description": "data_not_ready or storage_unavailable", "content": _PROBLEM_CONTENT},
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

    # Outages only. Any other database error is a bug in our query: a 500, so no one retries it.
    @app.exception_handler(OperationalError)
    @app.exception_handler(InterfaceError)
    @app.exception_handler(PoolTimeoutError)
    async def storage_unavailable(_request: Request, error: Exception) -> JSONResponse:
        log.error(
            "storage unavailable",
            exc_info=error,
            extra={"request_id": current_request().request_id},
        )
        return _storage_problem(STORAGE_DETAIL)

    @app.exception_handler(SchemaNotReadyError)
    async def schema_not_ready(_request: Request, error: SchemaNotReadyError) -> JSONResponse:
        return _storage_problem(str(error))

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, error: HTTPException) -> JSONResponse:
        # Starlette's 404 and 405 (with its `Allow` header); the code is the status's name.
        code = HTTPStatus(error.status_code).name.lower()
        return _problem(error.status_code, code, error.detail, headers=error.headers)


def unexpected_error() -> JSONResponse:
    """The answer to an exception nothing else handled; the middleware logs its traceback."""
    return _problem(500, "internal_error", UNEXPECTED_DETAIL)


def _storage_problem(detail: str) -> JSONResponse:
    return _problem(
        503, "storage_unavailable", detail, headers={"Retry-After": STORAGE_RETRY_AFTER}
    )


def _describe(problem: ErrorDetails) -> str:
    """`parameter: rule` for one pydantic error on a query parameter."""
    parameter = problem["loc"][1] if len(problem["loc"]) > 1 else problem["loc"][0]
    if problem["type"] == "extra_forbidden":
        return f"{parameter}: unknown parameter"
    return f"{parameter}: {str(problem['msg']).removeprefix('Value error, ')}"


def _madrid(instant: datetime) -> str:
    return to_madrid(instant).isoformat()


def _problem(
    status: int, code: str, detail: str, headers: Mapping[str, str] | None = None, **extra: Any
) -> JSONResponse:
    """The problem response; it notes its code for the request's log line and is never cached."""
    request = current_request()
    request.problem_code = code
    # With `type` about:blank, RFC 9457 wants the status phrase as `title`; `code` tells them apart.
    title = HTTPStatus(status).phrase
    body = Problem(
        title=title,
        status=status,
        detail=detail,
        code=code,
        request_id=request.request_id,
        **extra,
    )
    return JSONResponse(
        body.model_dump(exclude_none=True),
        status_code=status,
        headers={**(headers or {}), "Cache-Control": "no-store"},
        media_type="application/problem+json",
    )
