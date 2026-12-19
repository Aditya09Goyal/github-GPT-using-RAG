"""
Integration tests for the Postgres job queue and incremental re-indexing (skipped unless
TEST_DATABASE_URL is set). git, GitHub's API and the embedding model are replaced by fakes.
WARNING: drops and recreates the app's tables in that database — use a throwaway DB.
"""

import os
import shutil

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set")

from sqlalchemy import text  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.services import indexer, jobs, user_repos, users, vectorstore  # noqa: E402
from tests.test_hybrid_search_db import FakeEmbeddings  # noqa: E402

URL = "https://github.com/foo/bar"


class CountingEmbeddings(FakeEmbeddings):
    def __init__(self):
        self.embedded: list[str] = []

    def embed_documents(self, texts):
        self.embedded.extend(texts)
        return super().embed_documents(texts)


@pytest.fixture()
def db(monkeypatch):
    fake = CountingEmbeddings()
    monkeypatch.setattr(vectorstore, "get_embedding_model", lambda: fake)
    with vectorstore._engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        conn.execute(
            text("DROP TABLE IF EXISTS langchain_pg_embedding, langchain_pg_collection, index_jobs, user_repos, auth_users CASCADE")
        )
    vectorstore._stores.clear()
    vectorstore._overviews.clear()
    vectorstore._hybrid_ready = False
    vectorstore._hybrid_failed_at = 0.0
    users._cache.clear()
    jobs.ensure_table()
    user_repos.ensure_table()
    users.ensure_table()
    yield fake
    vectorstore._stores.clear()
    vectorstore._overviews.clear()
    vectorstore._hybrid_ready = False
    users._cache.clear()


def _backdate_heartbeat(name: str) -> None:
    with vectorstore._engine.begin() as conn:
        conn.execute(
            text("UPDATE index_jobs SET heartbeat_at = now() - interval '1 hour' WHERE collection_name = :n"), {"n": name}
        )


# ------------------------------------------------------------------ queue


def test_enqueue_merges_requesters(db):
    a = jobs.enqueue("foo-bar-1", URL, None, "alice")
    assert a.status == "queued" and a.requested_by == ["alice"]
    b = jobs.enqueue("foo-bar-1", URL, None, "bob")
    assert b.requested_by == ["alice", "bob"]
    assert jobs.enqueue("foo-bar-1", URL, None, "alice").requested_by == ["alice", "bob"]
    assert jobs.is_active("foo-bar-1") and jobs.requested_by("foo-bar-1") == ["alice", "bob"]


def test_queue_full_rolls_back(db, monkeypatch):
    monkeypatch.setattr(settings, "max_queued_jobs", 1)
    jobs.enqueue("repo-a-1", URL, None, "alice")
    with pytest.raises(jobs.QueueFull):
        jobs.enqueue("repo-b-1", URL, None, "alice")
    assert jobs.get_job("repo-b-1") is None  # the placeholder row was rolled back too
    jobs.enqueue("repo-a-1", URL, None, "bob")  # joining an active job is always allowed


def test_claim_order_and_parallel_limit(db, monkeypatch):
    monkeypatch.setattr(settings, "max_parallel_index_jobs", 1)
    jobs.enqueue("repo-a-1", URL, None, "alice")
    jobs.enqueue("repo-b-1", URL, "v1", "bob")
    first = jobs.claim_next("w1")
    assert first.collection_name == "repo-a-1" and first.status == "running" and first.attempts == 1
    assert jobs.claim_next("w2") is None  # one already running somewhere
    jobs.finish("repo-a-1", "done", "Done")
    second = jobs.claim_next("w2")
    assert second.collection_name == "repo-b-1" and second.ref == "v1"
    assert jobs.claim_next("w1") is None


def test_progress_updates_only_while_running(db):
    jobs.enqueue("repo-a-1", URL, None, "alice")
    jobs.update_job("repo-a-1", stage="ignored")  # still queued
    assert jobs.get_job("repo-a-1").stage != "ignored"
    jobs.claim_next("w")
    jobs.update_job("repo-a-1", stage="Embedding…", embedded=5)
    job = jobs.get_job("repo-a-1")
    assert job.stage == "Embedding…" and job.embedded == 5
    with pytest.raises(ValueError):
        jobs.update_job("repo-a-1", status="done")  # not updatable this way
    jobs.finish("repo-a-1", "failed", "Failed", error="boom")
    jobs.finish("repo-a-1", "done", "Done")  # already finished: no change
    assert jobs.get_job("repo-a-1").status == "failed"


def test_crashed_job_is_retried_then_failed(db, monkeypatch):
    monkeypatch.setattr(settings, "job_max_attempts", 2)
    jobs.enqueue("repo-a-1", URL, None, "alice")
    assert jobs.claim_next("w").attempts == 1
    _backdate_heartbeat("repo-a-1")  # the worker died: no heartbeat
    retried = jobs.claim_next("w")
    assert retried.collection_name == "repo-a-1" and retried.attempts == 2
    _backdate_heartbeat("repo-a-1")
    assert jobs.claim_next("w") is None
    job = jobs.get_job("repo-a-1")
    assert job.status == "failed" and job.error == jobs.CRASHED_MESSAGE


def test_heartbeat_keeps_a_long_job_alive(db):
    jobs.enqueue("repo-a-1", URL, None, "alice")
    jobs.claim_next("w")
    _backdate_heartbeat("repo-a-1")
    jobs.heartbeat("repo-a-1")
    assert jobs.claim_next("w2") is None and jobs.get_job("repo-a-1").status == "running"


def test_requeue_after_done(db):
    jobs.enqueue("repo-a-1", URL, None, "alice")
    jobs.claim_next("w")
    jobs.finish("repo-a-1", "done", "Done")
    again = jobs.enqueue("repo-a-1", URL, None, "bob")
    assert again.status == "queued" and again.requested_by == ["bob"] and again.attempts == 0


def test_token_versions(db):
    assert users.token_version("nobody") is None
    assert users.record_login("alice") == 0
    users.revoke_tokens("alice")
    assert users.token_version("alice") == 1
    assert users.record_login("alice") == 1  # a new login gets the new version


# ------------------------------------------------------------------ incremental indexing


@pytest.fixture()
def fake_repo(tmp_path, monkeypatch):
    """A repo on disk; every 'clone' copies it, like git would. Set .sha to change the commit."""
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "a.py").write_text("def alpha():\n    return 'alpha value'\n" * 3, encoding="utf-8")
    (src / "pkg" / "b.py").write_text("def beta():\n    return 'beta value'\n", encoding="utf-8")
    (src / "README.md").write_text("# Bar\nA test repo.\n", encoding="utf-8")

    class Repo:
        path = src
        sha = "1" * 40
        clones = 0

    def clone(repo_url, name, ref=None):
        Repo.clones += 1
        dest = tmp_path / f"clone{Repo.clones}"
        shutil.copytree(src, dest)
        return dest

    monkeypatch.setattr(indexer, "clone_repo", clone)
    monkeypatch.setattr(indexer, "get_commit_sha", lambda path: Repo.sha)
    monkeypatch.setattr(indexer, "_check_size", lambda url: None)
    monkeypatch.setattr(indexer, "build_overview", lambda url, path, files, ref=None: f"REPOSITORY OVERVIEW: foo/bar ({len(files)} files)")
    return Repo


def _run(name: str, login: str = "alice", ref: str | None = None) -> jobs.Job:
    jobs.enqueue(name, URL, ref, login)
    job = jobs.claim_next("test-worker")
    assert job is not None and job.collection_name == name
    indexer.run_index(job)
    return jobs.get_job(name)


def _chunks(name: str) -> dict[str, list[str]]:
    with vectorstore._engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT e.cmetadata->>'source', e.document, e.embedding::text FROM langchain_pg_embedding e "
                "JOIN langchain_pg_collection c ON c.uuid = e.collection_id WHERE c.name = :n ORDER BY 1, 2"
            ),
            {"n": name},
        ).all()
    out: dict[str, list[str]] = {}
    for source, doc, emb in rows:
        out.setdefault(source, []).append((doc, emb))
    return out


def test_first_index_then_only_changed_files_are_embedded(db, fake_repo):
    name = indexer.collection_name_for(URL)
    job = _run(name)
    assert job.status == "done", job.error
    first = _chunks(name)
    assert set(first) == {"__overview__", "pkg/a.py", "pkg/b.py", "README.md"}
    assert user_repos.has_repo("alice", name)
    info = vectorstore.index_info(name)
    assert info.reusable and info.commit_sha == "1" * 40 and set(info.files) == {"pkg/a.py", "pkg/b.py", "README.md"}

    # new commit: b.py changed, c.py added, README removed
    (fake_repo.path / "pkg" / "b.py").write_text("def beta():\n    return 'NEW beta'\n", encoding="utf-8")
    (fake_repo.path / "pkg" / "c.py").write_text("def gamma():\n    return 3\n", encoding="utf-8")
    (fake_repo.path / "README.md").unlink()
    fake_repo.sha = "2" * 40
    db.embedded.clear()
    job = _run(name, login="bob")
    assert job.status == "done", job.error

    # only the overview and the changed / new files were embedded — a.py's chunks were copied
    embedded_sources = {t.split("\n", 1)[0].split(" · ")[0] for t in db.embedded}
    assert embedded_sources == {"REPOSITORY OVERVIEW: foo/bar (3 files)", "File: pkg/b.py", "File: pkg/c.py"}
    second = _chunks(name)
    assert set(second) == {"__overview__", "pkg/a.py", "pkg/b.py", "pkg/c.py"}  # README gone
    assert second["pkg/a.py"] == first["pkg/a.py"]  # copied, embedding included
    assert "NEW beta" in second["pkg/b.py"][0][0]
    assert vectorstore.index_info(name).commit_sha == "2" * 40
    assert not vectorstore.collection_exists(f"{name}__tmp")
    # both users see the new commit and counts
    for login in ("alice", "bob"):
        repo = user_repos.get_repo(login, name)
        assert repo["commit_sha"] == "2" * 40 and repo["files"] == 3
        assert repo["chunks"] == sum(len(v) for v in second.values())


def test_same_commit_is_already_up_to_date(db, fake_repo):
    name = indexer.collection_name_for(URL)
    assert _run(name).status == "done"
    db.embedded.clear()
    job = _run(name, login="bob")
    assert job.status == "done" and job.stage == "Already up to date"
    assert db.embedded == []
    assert user_repos.has_repo("bob", name)


def test_index_from_another_model_is_rebuilt_in_full(db, fake_repo):
    name = indexer.collection_name_for(URL)
    assert _run(name).status == "done"
    with vectorstore._engine.begin() as conn:  # pretend it was built with the old MiniLM model
        conn.execute(
            text("UPDATE langchain_pg_collection SET cmetadata = cmetadata::jsonb - 'embedding_model' WHERE name = :n"),
            {"n": name},
        )
    vectorstore._stores.clear()
    assert not vectorstore.index_info(name).reusable
    db.embedded.clear()
    assert _run(name).status == "done"
    assert any("pkg/a.py" in t for t in db.embedded)  # everything embedded again
    assert vectorstore.index_info(name).reusable


def test_failed_index_keeps_the_old_one(db, fake_repo, monkeypatch):
    name = indexer.collection_name_for(URL)
    assert _run(name).status == "done"
    before = _chunks(name)
    fake_repo.sha = "3" * 40
    (fake_repo.path / "pkg" / "b.py").write_text("def beta():\n    return 'changed'\n", encoding="utf-8")

    def broken(*a, **k):
        raise RuntimeError("embedding server exploded")

    monkeypatch.setattr(indexer, "add_chunks_to_store", broken)
    job = _run(name)
    assert job.status == "failed" and "server error" in job.error and "exploded" not in job.error
    assert _chunks(name) == before
    assert not vectorstore.collection_exists(f"{name}__tmp")


def test_ref_gets_its_own_collection(db, fake_repo):
    plain = indexer.collection_name_for(URL)
    tagged = indexer.collection_name_for(URL, "v1.0")
    assert _run(plain).status == "done"
    job = _run(tagged, ref="v1.0")
    assert job.status == "done" and job.ref == "v1.0"
    assert user_repos.get_repo("alice", tagged)["ref"] == "v1.0"
    assert vectorstore.index_info(tagged).ref == "v1.0"


def test_too_many_files_fails_with_a_clear_message(db, fake_repo, monkeypatch):
    monkeypatch.setattr(settings, "max_files", 1)
    job = _run(indexer.collection_name_for(URL))
    assert job.status == "failed" and "can index up to 1" in job.error
