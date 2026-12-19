"""
Errors and request ids.

Every request gets a short random id. It is added to every log line written while handling the
request and sent back in the X-Request-ID header. Unexpected errors are logged in full on the server,
but the browser only ever sees "Something went wrong (id: 1a2b3c4d)" — never exception text, which can
contain file paths, SQL or connection details. Users can quote the id; grep the logs for it.

Errors whose message IS meant for the user (repo too big, repo not found, ...) raise UserFacingError.
"""

import json
import logging
import uuid
from contextvars import ContextVar

from fastapi import Request
from fastapi.responses import JSONResponse

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

logger = logging.getLogger(__name__)


class UserFacingError(Exception):
    """An error whose message is safe and useful to show to the user as-is."""


def new_error_id() -> str:
    return uuid.uuid4().hex[:8]


def current_error_id() -> str:
    """The request id, or a fresh id outside a request (background jobs)."""
    rid = request_id_var.get()
    return rid if rid != "-" else new_error_id()


def public_message(what: str = "Something went wrong", error_id: str | None = None) -> str:
    return f"{what} — please try again. If it keeps happening, quote this id: {error_id or current_error_id()}"


class RequestIdFilter(logging.Filter):
    """Adds %(request_id)s to every log record (also third-party ones)."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        return True


class RequestIdMiddleware:
    """
    Pure ASGI middleware (BaseHTTPMiddleware would buffer the SSE stream).
    Always generates the id itself — a client-supplied one could be used to forge log lines.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        rid = new_error_id()
        token = request_id_var.set(rid)
        # also kept on the request: the catch-all 500 handler runs OUTSIDE this middleware (Starlette's
        # ServerErrorMiddleware is outermost), after the context variable has been reset
        scope.setdefault("state", {})["request_id"] = rid

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [(b"x-request-id", rid.encode())]
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            request_id_var.reset(token)


class BodySizeLimitMiddleware:
    """
    Refuses request bodies larger than max_bytes with 413 before they are parsed.
    Checks Content-Length up front, and also counts the bytes of bodies sent without one (chunked).
    """

    def __init__(self, app, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    too_big = int(value) > self.max_bytes
                except ValueError:
                    too_big = True
                if too_big:
                    return await _send_json(send, 413, {"detail": "Request is too large."})

        received = 0
        too_large = False
        response_started = False

        async def counting_receive():
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    too_large = True
                    raise _BodyTooLarge()
            return message

        async def guarded_send(message):
            nonlocal response_started
            if too_large:
                # the app's own reaction to the aborted body (FastAPI turns it into a 400 "error parsing
                # the body") is dropped — the client gets the 413 below instead
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except Exception:
            if not too_large:
                raise
        if too_large and not response_started:
            await _send_json(send, 413, {"detail": "Request is too large."})


class _BodyTooLarge(Exception):
    pass


async def _send_json(send, status: int, data: dict) -> None:
    body = json.dumps(data).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Last line of defence: anything not caught by a route becomes a generic 500 with the request id."""
    rid = getattr(request.state, "request_id", None) or new_error_id()
    token = request_id_var.set(rid)  # so this log line carries the id the user sees
    try:
        logger.exception(f"Unhandled error on {request.method} {request.url.path} (id: {rid})", exc_info=exc)
    finally:
        request_id_var.reset(token)
    return JSONResponse(
        status_code=500, content={"detail": public_message(error_id=rid)}, headers={"X-Request-ID": rid}
    )
