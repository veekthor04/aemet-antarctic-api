"""Request IDs, the one log line per request and the answer to an unexpected error.

A pure ASGI middleware, not `BaseHTTPMiddleware`, as Starlette's docs advise. It also answers an
unexpected error itself: Starlette's own 500 handler runs outside every user middleware, so its
response would lack the request ID and this log line, and the server would log the error again.
"""

import logging
import re
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# What a caller may send as its own ID: nothing that could break or forge a log line.
CALLER_ID: Final = re.compile(r"[A-Za-z0-9._-]{1,64}", re.ASCII)

log = logging.getLogger(__name__)


@dataclass(slots=True)
class RequestContext:
    """The current request's ID, and its problem `code` once a problem answers it."""

    request_id: str
    problem_code: str | None = None


_current: ContextVar[RequestContext] = ContextVar("request")


def current_request() -> RequestContext:
    """The request being answered; only valid inside the middleware."""
    return _current.get()


class RequestMiddleware:
    """Give each request an ID, put it on the response and log one line when it is answered."""

    def __init__(self, app: ASGIApp, *, unexpected_error: Callable[[], Response]) -> None:
        self.app = app
        self.unexpected_error = unexpected_error

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        sent_id = Headers(scope=scope).get("x-request-id", "")
        context = RequestContext(sent_id if CALLER_ID.fullmatch(sent_id) else uuid.uuid4().hex)
        token = _current.set(context)
        status: int | None = None

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = context.request_id
            await send(message)

        try:
            try:
                await self.app(scope, receive, send_with_id)
            except Exception:
                log.exception("unexpected error", extra={"request_id": context.request_id})
                if status is not None:  # the answer has begun; only the server can end it
                    raise
                await self.unexpected_error()(scope, receive, send_with_id)
        finally:
            _log_request(scope, context, status, time.perf_counter() - started)
            _current.reset(token)


def _log_request(scope: Scope, context: RequestContext, status: int | None, seconds: float) -> None:
    fields = {
        "request_id": context.request_id,
        "method": scope["method"],
        "path": scope["path"],
        "query": scope["query_string"].decode("latin-1"),
        "status": status,
        "duration_ms": round(seconds * 1000, 3),
    }
    if context.problem_code is not None:
        fields["code"] = context.problem_code
    log.info("request", extra=fields)
