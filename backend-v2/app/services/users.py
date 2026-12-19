"""
Signed-in users and login revocation.

Every login token (JWT) carries the user's token_version. Signing out bumps the version, which makes
every token issued before it invalid at once — on every device — even though JWTs can't be "deleted".
The version is cached for a few seconds per process so a normal request costs no extra DB round trip
most of the time; a sign-out in another process takes effect within REVOCATION_CACHE_SECONDS.
"""

import threading
import time

from sqlalchemy import text

from app.services.vectorstore import _engine

REVOCATION_CACHE_SECONDS = 30

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS auth_users (
    login          TEXT PRIMARY KEY,
    token_version  INTEGER NOT NULL DEFAULT 0,
    last_login_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

_cache: dict[str, tuple[int | None, float]] = {}
_cache_lock = threading.Lock()


def ensure_table() -> None:
    with _engine.begin() as conn:
        conn.execute(text(CREATE_SQL))


def record_login(login: str) -> int:
    """Creates / updates the user and returns the token_version to put into the new token."""
    with _engine.begin() as conn:
        version = conn.execute(
            text(
                """
                INSERT INTO auth_users (login) VALUES (:login)
                ON CONFLICT (login) DO UPDATE SET last_login_at = now()
                RETURNING token_version
                """
            ),
            {"login": login},
        ).scalar_one()
    _remember(login, version)
    return version


def token_version(login: str) -> int | None:
    """Current token_version of the user (None = unknown user), cached briefly."""
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(login)
    if hit and now - hit[1] < REVOCATION_CACHE_SECONDS:
        return hit[0]
    with _engine.connect() as conn:
        version = conn.execute(
            text("SELECT token_version FROM auth_users WHERE login = :login"), {"login": login}
        ).scalar()
    _remember(login, version)
    return version


def revoke_tokens(login: str) -> None:
    """Signs the user out everywhere: every token issued so far stops working."""
    with _engine.begin() as conn:
        version = conn.execute(
            text(
                "UPDATE auth_users SET token_version = token_version + 1 WHERE login = :login RETURNING token_version"
            ),
            {"login": login},
        ).scalar()
    _remember(login, version)


def _remember(login: str, version: int | None) -> None:
    with _cache_lock:
        _cache[login] = (version, time.monotonic())
