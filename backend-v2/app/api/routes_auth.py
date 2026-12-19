import hmac
import secrets
import time
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from app.core.auth import (
    CSRF_HEADER,
    CSRF_VALUE,
    clear_login_cookie,
    create_token,
    current_user,
    set_login_cookie,
    token_from_request,
)
from app.core.config import settings
from app.core.errors import new_error_id
from app.core.logging import get_logger
from app.core.ratelimit import limiter
from app.services import users

logger = get_logger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])

CALLBACK_PATH = "/auth/github/callback"
STATE_COOKIE = "ghgpt_oauth_nonce"
STATE_TTL_SECONDS = 600


def _callback_url() -> str:
    return settings.backend_url.rstrip("/") + CALLBACK_PATH


def _state_cookie_path() -> str:
    # only sent back to the auth routes, as the browser sees them ("/api/auth" behind the proxy)
    return settings.cookie_path.rstrip("/") + "/auth"


def _make_state(nonce: str) -> str:
    # signed + short-lived; the nonce inside must match the cookie set in THIS browser (see _check_state)
    return jwt.encode(
        {"n": nonce, "exp": int(time.time()) + STATE_TTL_SECONDS},
        settings.jwt_secret,
        algorithm="HS256",
    )


def _check_state(state: str, cookie_nonce: str | None) -> bool:
    """
    Login CSRF protection: the state must be ours (signature), fresh (exp), and belong to the browser
    that started the login (nonce == cookie). Without the cookie check an attacker could send someone
    a callback link carrying the attacker's own code and log them into the attacker's account.
    """
    if not cookie_nonce:
        return False
    try:
        data = jwt.decode(state, settings.jwt_secret, algorithms=["HS256"])
    except jwt.InvalidTokenError:
        return False
    return hmac.compare_digest(str(data.get("n", "")), cookie_nonce)


def _to_frontend(**params) -> RedirectResponse:
    # no secret ever goes in this URL — the login itself travels in the HttpOnly cookie
    url = settings.frontend_url.rstrip("/") + "/"
    return RedirectResponse(f"{url}#{urlencode(params)}" if params else url)


def _clear_state_cookie(response: Response) -> None:
    response.delete_cookie(
        STATE_COOKIE, path=_state_cookie_path(), httponly=True, secure=settings.cookie_secure, samesite="lax"
    )


@router.get("/github/login")
@limiter.limit(settings.rate_limit_auth)
def github_login(request: Request):
    """
    Step 1: send the user to GitHub's "Authorize this app" page.
    """
    if not settings.github_client_id:
        raise HTTPException(
            status_code=500,
            detail="GitHub login isn't configured (GITHUB_CLIENT_ID missing).",
        )
    nonce = secrets.token_urlsafe(16)
    query = urlencode(
        {
            "client_id": settings.github_client_id,
            "redirect_uri": _callback_url(),
            "scope": "read:user",
            "state": _make_state(nonce),
        }
    )
    response = RedirectResponse(f"https://github.com/login/oauth/authorize?{query}")
    # SameSite=Lax: still sent when GitHub redirects the browser back here (a top-level GET)
    response.set_cookie(
        STATE_COOKIE,
        nonce,
        max_age=STATE_TTL_SECONDS,
        path=_state_cookie_path(),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    return response


@router.get("/github/callback")
@limiter.limit(settings.rate_limit_auth)
def github_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None
):
    """
    Step 2: GitHub sends the user back here with a one-time ?code=.
    We swap the code for a GitHub access token, read the user's profile, then give the browser
    OUR token in an HttpOnly cookie and forget GitHub's.
    """
    if error or not code:
        response = _to_frontend(auth_error="GitHub login was cancelled.")
        _clear_state_cookie(response)
        return response
    if not state or not _check_state(state, request.cookies.get(STATE_COOKIE)):
        response = _to_frontend(auth_error="Login expired or was started in another browser — please try again.")
        _clear_state_cookie(response)
        return response

    try:
        with httpx.Client(timeout=10) as client:
            res = client.post(
                "https://github.com/login/oauth/access_token",
                data={
                    "client_id": settings.github_client_id,
                    "client_secret": settings.github_client_secret,
                    "code": code,
                    "redirect_uri": _callback_url(),
                },
                headers={"Accept": "application/json"},
            )
            gh_token = res.json().get("access_token")
            if not gh_token:
                raise ValueError(res.json().get("error_description", "no access token"))

            user = client.get(
                "https://api.github.com/user",
                headers={
                    "Authorization": f"Bearer {gh_token}",
                    "Accept": "application/vnd.github+json",
                },
            ).json()
            if not user.get("login"):
                raise ValueError("GitHub returned no user")
        version = users.record_login(user["login"])
    except Exception:
        error_id = new_error_id()
        logger.exception(f"GitHub login failed (id: {error_id})")
        response = _to_frontend(auth_error=f"GitHub login failed — please try again (id: {error_id}).")
        _clear_state_cookie(response)
        return response

    logger.info(f"User signed in: {user.get('login')}")
    response = _to_frontend(login="ok")
    set_login_cookie(response, create_token(user, version))
    _clear_state_cookie(response)
    return response


@router.get("/me")
def me(user: dict = Depends(current_user)):
    """
    Who is logged in (the frontend calls this on page load — it can't read the HttpOnly cookie itself).
    """
    return {"login": user["sub"], "name": user["name"], "avatar_url": user["avatar"]}


@router.post("/logout", status_code=204)
def logout(request: Request):
    """
    Signs out on EVERY device: bumps the user's token version (all their tokens stop working)
    and clears the cookie. Works even if the token already expired.
    """
    if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        raise HTTPException(status_code=403, detail="Missing CSRF header — reload the page and try again.")
    token, _ = token_from_request(request)
    if token:
        try:
            payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], options={"verify_exp": False})
            users.revoke_tokens(payload["sub"])
        except (jwt.InvalidTokenError, KeyError):
            pass
    response = Response(status_code=204)
    clear_login_cookie(response)
    return response
