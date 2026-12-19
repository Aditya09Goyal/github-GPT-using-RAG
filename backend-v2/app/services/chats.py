"""
Saved chat history: one row per (user, repo) holding that chat's messages as JSON.

Stored on the server so a conversation follows the user to any browser or device. Each user
only ever reads and writes their own rows (the routes check the repo is in their list), and
removing a repo from the list deletes its chat too.
"""

import json

from sqlalchemy import text

from app.core.db import engine

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS chats (
    login           TEXT NOT NULL,
    collection_name TEXT NOT NULL,
    messages        JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (login, collection_name)
)
"""


def ensure_table() -> None:
    with engine.begin() as conn:
        conn.execute(text(CREATE_SQL))


def get_chat(login: str, collection_name: str) -> tuple[list[dict], str | None]:
    """(messages, ISO time of the last save) — ([], None) when nothing was saved yet."""
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT messages, updated_at FROM chats WHERE login = :login AND collection_name = :name"),
            {"login": login, "name": collection_name},
        ).first()
    if not row:
        return [], None
    return list(row[0] or []), row[1].isoformat()


def save_chat(login: str, collection_name: str, messages: list[dict]) -> str | None:
    """Replaces the saved chat (an empty list deletes it). Returns the new updated_at."""
    if not messages:
        delete_chat(login, collection_name)
        return None
    with engine.begin() as conn:
        updated = conn.execute(
            text("""
                INSERT INTO chats (login, collection_name, messages, updated_at)
                VALUES (:login, :name, CAST(:messages AS jsonb), now())
                ON CONFLICT (login, collection_name)
                DO UPDATE SET messages = EXCLUDED.messages, updated_at = now()
                RETURNING updated_at
                """),
            {"login": login, "name": collection_name, "messages": json.dumps(messages)},
        ).scalar_one()
    return updated.isoformat()


def delete_chat(login: str, collection_name: str) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("DELETE FROM chats WHERE login = :login AND collection_name = :name"),
            {"login": login, "name": collection_name},
        )
