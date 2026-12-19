"""
Login tokens.

The token (a JWT signed with jwt_secret) lives in an HttpOnly cookie: page JavaScript can never read it,
so an XSS bug can't steal it. Scripts and API clients may still send it as  Authorization: Bearer <token>.

Cookies are sent by the browser automatically, which opens the door to CSRF (another site making the
user's browser call our API). Two defences:
  - SameSite=Lax (default): the browser doesn't send the cookie on cross-site POST/DELETE at all;
  - every state-changing request authenticated by the cookie must carry  X-Requested-With: ghgpt.
    A custom header forces a CORS preflight, which only our own frontend's origin passes.
"""

import time

import jwt
from fastapi import Header, HTTPException, Request, Response

from app.core.config import settings
from app.services import users

CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "ghgpt"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def create_token(user: dict, token_version: int) -> str:
    """
    Our own login token. Holds only public GitHub profile info; the GitHub access token is never stored.
    `ver` ties it to the user's token_version, so signing out revokes it.
    """
    now = int(time.time())
    payload = {
        "sub": user["login"],
        "name": user.get("name") or user["login"],
        "avatar": user.get("avatar_url", ""),
        "ver": token_version,
        "iat": now,
        "exp": now + settings.jwt_expire_hours * 3600,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], options={"require": ["exp", "sub"]})
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Your login expired — sign in again.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid login — sign in again.")


def token_from_request(request: Request) -> tuple[str | None, bool]:
    """(token, came_from_cookie). A Bearer header wins over the cookie."""
    header = request.headers.get("authorization", "")
    if header.startswith("Bearer "):
        return header.removeprefix("Bearer ").strip() or None, False
    return request.cookies.get(settings.auth_cookie_name) or None, True


def current_user(request: Request, authorization: str | None = Header(default=None)) -> dict:
    """
    FastAPI dependency: add `user: dict = Depends(current_user)` to any route to require login.
    (`authorization` is declared so the API docs show the Bearer option; the value is read from the request.)
    """
    token, from_cookie = token_from_request(request)
    if not token:
        raise HTTPException(status_code=401, detail="Sign in with GitHub to do this.")
    payload = decode_token(token)

    if from_cookie and request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        raise HTTPException(status_code=403, detail="Missing CSRF header — reload the page and try again.")

    if payload.get("ver") is None or users.token_version(payload["sub"]) != payload["ver"]:
        raise HTTPException(status_code=401, detail="You were signed out — sign in again.")
    return payload


def set_login_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        settings.auth_cookie_name,
        token,
        max_age=settings.jwt_expire_hours * 3600,
        path=settings.cookie_path,
        httponly=True,
        secure=settings.cookie_secure or settings.auth_cookie_samesite == "none",
        samesite=settings.auth_cookie_samesite,
    )


def clear_login_cookie(response: Response) -> None:
    response.delete_cookie(
        settings.auth_cookie_name,
        path=settings.cookie_path,
        httponly=True,
        secure=settings.cookie_secure or settings.auth_cookie_samesite == "none",
        samesite=settings.auth_cookie_samesite,
    )
