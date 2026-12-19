"""
Saved chat history (GET / PUT /chats/{collection_name}).
The route tests fake the database; the last tests use a real Postgres and run only when
TEST_DATABASE_URL is set (they drop and recreate the chats table — use a throwaway DB).
"""

import os

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api import routes_history
from app.core import auth
from app.core.ratelimit import limiter
from app.main import app
from app.schemas.chat import MAX_SAVED_CONTENT_CHARS, MAX_SAVED_MESSAGES, SaveChatRequest
from app.services import chats, users

NAME = "foo-bar-12345678"
CSRF = {"X-Requested-With": "ghgpt"}
MESSAGES = [
    {"id": "u1", "role": "user", "content": "Where is login?"},
    {
        "id": "a1",
        "role": "assistant",
        "content": "In auth.py [1].",
        "sources": ["app/auth.py"],
        "citations": [{"path": "app/auth.py", "start_line": 12, "end_line": 40}],
        "feedback": "up",
        "ms": 3200.5,
    },
]


def bearer(login: str) -> dict:
    return {"Authorization": "Bearer " + auth.create_token({"login": login, "name": login, "avatar_url": ""}, 0)}


@pytest.fixture()
def fake_db(monkeypatch):
    """Alice has the repo, Bob doesn't; chats live in a dict."""
    limiter.reset()
    monkeypatch.setattr(users, "token_version", lambda login: 0)
    monkeypatch.setattr(routes_history.user_repos, "has_repo", lambda login, name: login == "alice")
    store: dict[tuple[str, str], list[dict]] = {}
    monkeypatch.setattr(chats, "get_chat", lambda login, name: (store.get((login, name), []), "2026-01-01T00:00:00+00:00" if (login, name) in store else None))

    def save(login, name, messages):
        if messages:
            store[(login, name)] = messages
        else:
            store.pop((login, name), None)
        return "2026-01-01T00:00:01+00:00" if messages else None

    monkeypatch.setattr(chats, "save_chat", save)
    yield store
    limiter.reset()


@pytest.fixture()
def client():
    return TestClient(app)


def test_save_then_load_round_trip(client, fake_db):
    assert client.get(f"/chats/{NAME}", headers=bearer("alice")).json() == {"messages": []}
    res = client.put(f"/chats/{NAME}", json={"messages": MESSAGES}, headers=bearer("alice"))
    assert res.status_code == 200 and res.json()["updated_at"]
    loaded = client.get(f"/chats/{NAME}", headers=bearer("alice")).json()
    assert loaded["messages"][1]["citations"] == MESSAGES[1]["citations"]
    assert loaded["messages"][1]["feedback"] == "up"
    assert fake_db[("alice", NAME)][0] == MESSAGES[0]  # unset fields are neither stored nor sent back
    assert loaded["messages"][0] == MESSAGES[0]


def test_only_your_own_repos(client, fake_db):
    assert client.get(f"/chats/{NAME}").status_code == 401
    assert client.get(f"/chats/{NAME}", headers=bearer("bob")).status_code == 404
    assert client.put(f"/chats/{NAME}", json={"messages": MESSAGES}, headers=bearer("bob")).status_code == 404
    assert fake_db == {}
    assert client.get("/chats/bad..name", headers=bearer("alice")).status_code == 404


def test_cookie_login_needs_the_csrf_header(client, fake_db):
    client.cookies.set("ghgpt_session", auth.create_token({"login": "alice", "name": "a", "avatar_url": ""}, 0))
    assert client.put(f"/chats/{NAME}", json={"messages": MESSAGES}).status_code == 403
    assert client.put(f"/chats/{NAME}", json={"messages": MESSAGES}, headers=CSRF).status_code == 200


def test_empty_list_deletes_the_chat(client, fake_db):
    client.put(f"/chats/{NAME}", json={"messages": MESSAGES}, headers=bearer("alice"))
    res = client.put(f"/chats/{NAME}", json={"messages": []}, headers=bearer("alice"))
    assert res.status_code == 200 and res.json() == {"updated_at": None}
    assert fake_db == {}


def test_unknown_fields_are_dropped(client, fake_db):
    extra = [{**MESSAGES[0], "streaming": True, "html": "<script>"}]
    client.put(f"/chats/{NAME}", json={"messages": extra}, headers=bearer("alice"))
    assert fake_db[("alice", NAME)] == [MESSAGES[0]]


@pytest.mark.parametrize(
    "messages",
    [
        [{"id": "x", "role": "system", "content": "hi"}],  # only user / assistant
        [{"id": "", "role": "user", "content": "hi"}],
        [{"id": "x", "role": "user", "content": "a" * (MAX_SAVED_CONTENT_CHARS + 1)}],
        [{"id": "x", "role": "user", "content": "hi", "feedback": "meh"}],
        [{"id": "x", "role": "assistant", "content": "hi", "sources": ["a.py"] * 41}],
        [{"id": str(i), "role": "user", "content": "hi"} for i in range(MAX_SAVED_MESSAGES + 1)],
    ],
)
def test_limits(messages):
    with pytest.raises(ValidationError):
        SaveChatRequest(messages=messages)


def test_rejected_body_is_422_not_saved(client, fake_db):
    bad = [{"id": "x", "role": "system", "content": "hi"}]
    assert client.put(f"/chats/{NAME}", json={"messages": bad}, headers=bearer("alice")).status_code == 422
    assert fake_db == {}


def test_save_is_rate_limited(client, fake_db, monkeypatch):
    statuses = [
        client.put(f"/chats/{NAME}", json={"messages": MESSAGES}, headers=bearer("alice")).status_code
        for _ in range(61)
    ]
    assert statuses[:60] == [200] * 60 and statuses[60] == 429


# ------------------------------------------------------------------ real Postgres

db_only = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set")


@pytest.fixture()
def real_db():
    from sqlalchemy import text

    from app.core.db import engine

    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS chats"))
    chats.ensure_table()
    chats.ensure_table()  # idempotent


@db_only
def test_db_save_load_replace_delete(real_db):
    assert chats.get_chat("alice", NAME) == ([], None)
    first = chats.save_chat("alice", NAME, MESSAGES)
    messages, updated = chats.get_chat("alice", NAME)
    assert messages == MESSAGES and updated == first
    chats.save_chat("alice", NAME, MESSAGES[:1])  # replaces, doesn't append
    assert chats.get_chat("alice", NAME)[0] == MESSAGES[:1]
    assert chats.get_chat("bob", NAME) == ([], None)  # per user
    assert chats.save_chat("alice", NAME, []) is None
    assert chats.get_chat("alice", NAME) == ([], None)


@db_only
def test_db_unicode_and_delete(real_db):
    text_ = "naïve — 日本語 【1†L1】 \"quotes\" \\\\ back"
    chats.save_chat("alice", NAME, [{"id": "u", "role": "user", "content": text_}])
    assert chats.get_chat("alice", NAME)[0][0]["content"] == text_
    chats.delete_chat("alice", NAME)
    assert chats.get_chat("alice", NAME) == ([], None)
