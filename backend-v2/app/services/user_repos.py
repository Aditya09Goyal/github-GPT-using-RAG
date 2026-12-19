from sqlalchemy import text

from app.core.db import engine
from app.core.logging import get_logger

logger = get_logger(__name__)

# Which user has which repo in their sidebar.
# The vectors themselves are shared (same public code = index once), but every user
# only ever sees and chats with the repos they added.
CREATE_SQL = """
CREATE TABLE IF NOT EXISTS user_repos (
    login           TEXT NOT NULL,
    collection_name TEXT NOT NULL,
    repo_url        TEXT NOT NULL,
    files           INTEGER NOT NULL DEFAULT 0,
    chunks          INTEGER NOT NULL DEFAULT 0,
    indexed_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (login, collection_name)
)
"""


def ensure_table() -> None:
    with engine.begin() as conn:
        conn.execute(text(CREATE_SQL))
        # added later: which commit was indexed (old rows stay NULL → links fall back to HEAD)
        conn.execute(text("ALTER TABLE user_repos ADD COLUMN IF NOT EXISTS commit_sha TEXT"))
        # added later: which branch / tag / commit was asked for (NULL = the default branch)
        conn.execute(text("ALTER TABLE user_repos ADD COLUMN IF NOT EXISTS ref TEXT"))


def list_repos(login: str) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT collection_name, repo_url, ref, files, chunks, indexed_at, commit_sha FROM user_repos "
                "WHERE login = :login ORDER BY indexed_at DESC"
            ),
            {"login": login},
        ).mappings()
        return [dict(r) for r in rows]


def has_repo(login: str, collection_name: str) -> bool:
    with engine.connect() as conn:
        return bool(
            conn.execute(
                text("SELECT 1 FROM user_repos WHERE login = :login AND collection_name = :name"),
                {"login": login, "name": collection_name},
            ).first()
        )


def access(login: str, collection_name: str) -> tuple[bool, bool, str | None]:
    """
    (repo is in this user's list, repo has vectors, embedding model it was indexed with)
    — all answered in ONE round trip, because every chat request checks them.
    The model is None for repos indexed before it was recorded.
    """
    sql = text("""
        SELECT
          EXISTS (SELECT 1 FROM user_repos WHERE login = :login AND collection_name = :name),
          EXISTS (
            SELECT 1 FROM langchain_pg_embedding e
            JOIN langchain_pg_collection c ON c.uuid = e.collection_id
            WHERE c.name = :name
          ),
          (SELECT c.cmetadata->>'embedding_model' FROM langchain_pg_collection c WHERE c.name = :name)
        """)
    with engine.connect() as conn:
        row = conn.execute(sql, {"login": login, "name": collection_name}).first()
    return bool(row[0]), bool(row[1]), row[2]


def get_repo(login: str, collection_name: str) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT collection_name, repo_url, ref, files, chunks, indexed_at, commit_sha FROM user_repos "
                "WHERE login = :login AND collection_name = :name"
            ),
            {"login": login, "name": collection_name},
        ).mappings().first()
        return dict(row) if row else None


def add_repo(
    login: str,
    collection_name: str,
    repo_url: str,
    files: int,
    chunks: int,
    commit_sha: str | None = None,
    ref: str | None = None,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO user_repos (login, collection_name, repo_url, ref, files, chunks, commit_sha)
                VALUES (:login, :name, :url, :ref, :files, :chunks, :sha)
                ON CONFLICT (login, collection_name)
                DO UPDATE SET repo_url = :url, ref = :ref, files = :files, chunks = :chunks,
                              commit_sha = :sha, indexed_at = now()
                """),
            {
                "login": login,
                "name": collection_name,
                "url": repo_url,
                "ref": ref,
                "files": files,
                "chunks": chunks,
                "sha": commit_sha,
            },
        )


def set_index_stats(collection_name: str, commit_sha: str, files: int, chunks: int) -> None:
    """After a (re-)index, every user who has this repo sees the new commit and counts."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE user_repos SET commit_sha = :sha, files = :files, chunks = :chunks, indexed_at = now() "
                "WHERE collection_name = :name"
            ),
            {"sha": commit_sha, "files": files, "chunks": chunks, "name": collection_name},
        )


def remove_repo(login: str, collection_name: str) -> int:
    """
    Removes the repo from this user's list. Returns how many users still have it.
    """
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM user_repos WHERE login = :login AND collection_name = :name"),
            {"login": login, "name": collection_name},
        )
        return (
            conn.execute(
                text("SELECT count(*) FROM user_repos WHERE collection_name = :name"),
                {"name": collection_name},
            ).scalar()
            or 0
        )


def known_stats(collection_name: str) -> tuple[int, int, str | None]:
    """
    files / chunks / indexed commit of an already-indexed repo (from its most recent index).
    """
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT files, chunks, commit_sha FROM user_repos "
                "WHERE collection_name = :name ORDER BY indexed_at DESC LIMIT 1"
            ),
            {"name": collection_name},
        ).first()
        return (row[0], row[1], row[2]) if row else (0, 0, None)
