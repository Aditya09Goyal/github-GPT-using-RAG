"""
Per-user rate limits with slowapi.

Signed-in requests are counted per GitHub login (so one user can't use up the shared Groq quota,
whatever IP they come from); anonymous ones per client IP. The login is read from the signed token
without a DB call — a forged token fails the signature check and is counted by IP instead.
"""

import math
import time

import jwt
from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.core.auth import token_from_request
from app.core.config import settings


def rate_limit_key(request: Request) -> str:
    token, _ = token_from_request(request)
    if token:
        try:
            payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
            if payload.get("sub"):
                return f"user:{payload['sub']}"
        except jwt.InvalidTokenError:
            pass
    return f"ip:{get_remote_address(request)}"


limiter = Limiter(
    key_func=rate_limit_key,
    storage_uri=settings.rate_limit_storage_uri,
    strategy="moving-window",  # a sliding window: no burst of 2x the limit around a window boundary
)


def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    retry_after = None
    try:
        item, args = request.state.view_rate_limit  # (the limit that was hit, [key, scope])
        reset_at, _remaining = limiter.limiter.get_window_stats(item, *args)
        retry_after = max(1, math.ceil(reset_at - time.time()))
    except Exception:  # noqa: BLE001 — the message works without the exact wait time
        pass
    wait = f" Try again in {retry_after} s." if retry_after else " Try again in a bit."
    headers = {"Retry-After": str(retry_after)} if retry_after else {}
    return JSONResponse(
        status_code=429,
        content={"detail": f"Too many requests (limit: {exc.limit.limit}).{wait}"},
        headers=headers,
    )
