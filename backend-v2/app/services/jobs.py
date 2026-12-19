"""
Indexing jobs, stored in Postgres.

Before: jobs lived in a Python dict, so a restart lost every queued and running job, and each server
process had its own queue and lock (two processes = two repos embedding at once = out of memory).
Now the table below IS the queue:
  - jobs survive restarts; a job whose process died is noticed (no heartbeat) and retried / failed;
  - any number of worker processes can share it. Claiming runs under a Postgres advisory lock held only
    for that one short transaction (works through Neon's connection pooler, unlike session locks),
    and at most max_parallel_index_jobs jobs run at once across ALL processes.
"""

import os
import socket
import threading
from dataclasses import dataclass, field

from sqlalchemy import text

from app.core.config import settings
from app.core.db import engine

ACTIVE = ("queued", "running")
# arbitrary constant: the key of the advisory lock that serialises job claims
_CLAIM_LOCK_KEY = 7_315_002_441

# Set when a job is queued, so a worker in the same process starts at once instead of at its next poll.
wakeup = threading.Event()

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS index_jobs (
    collection_name TEXT PRIMARY KEY,
    repo_url        TEXT NOT NULL,
    ref             TEXT,
    status          TEXT NOT NULL,
    stage           TEXT NOT NULL DEFAULT '',
    files           INTEGER NOT NULL DEFAULT 0,
    chunks          INTEGER NOT NULL DEFAULT 0,
    embedded        INTEGER NOT NULL DEFAULT 0,
    error           TEXT,
    commit_sha      TEXT,
    requested_by    TEXT[] NOT NULL DEFAULT '{}',
    attempts        INTEGER NOT NULL DEFAULT 0,
    worker          TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    heartbeat_at    TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ
)
"""

CRASHED_MESSAGE = (
    "The server stopped twice while indexing this repo (usually: it ran out of memory). "
    "It is probably too big for the free server — try a smaller repo."
)


class QueueFull(Exception):
    pass


@dataclass
class Job:
    collection_name: str
    repo_url: str
    ref: str | None = None
    status: str = "queued"  # queued | running | done | failed
    stage: str = ""
    files: int = 0
    chunks: int = 0
    embedded: int = 0
    error: str | None = None
    commit_sha: str | None = None
    requested_by: list[str] = field(default_factory=list)
    attempts: int = 0
    started_at: float = 0.0  # unix time; when the job was created (what the frontend's timer shows)

    def to_dict(self) -> dict:
        """What the API returns — never who else requested the repo."""
        return {
            "collection_name": self.collection_name,
            "repo_url": self.repo_url,
            "ref": self.ref,
            "status": self.status,
            "stage": self.stage,
            "files": self.files,
            "chunks": self.chunks,
            "embedded": self.embedded,
            "error": self.error,
            "started_at": self.started_at,
            "commit_sha": self.commit_sha,
        }


_COLUMNS = (
    "collection_name, repo_url, ref, status, stage, files, chunks, embedded, error, commit_sha, "
    "requested_by, attempts, extract(epoch FROM created_at) AS started_at"
)


def _job(row) -> Job:
    m = dict(row)
    return Job(
        collection_name=m["collection_name"],
        repo_url=m["repo_url"],
        ref=m["ref"],
        status=m["status"],
        stage=m["stage"],
        files=m["files"],
        chunks=m["chunks"],
        embedded=m["embedded"],
        error=m["error"],
        commit_sha=m["commit_sha"],
        requested_by=list(m["requested_by"] or []),
        attempts=m["attempts"],
        started_at=float(m["started_at"] or 0),
    )


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"


def ensure_table() -> None:
    with engine.begin() as conn:
        conn.execute(text(CREATE_SQL))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_index_jobs_status ON index_jobs (status, created_at)"))


def get_job(collection_name: str) -> Job | None:
    with engine.connect() as conn:
        row = conn.execute(
            text(f"SELECT {_COLUMNS} FROM index_jobs WHERE collection_name = :n"), {"n": collection_name}
        ).mappings().first()
    return _job(row) if row else None


def is_active(collection_name: str) -> bool:
    job = get_job(collection_name)
    return bool(job and job.status in ACTIVE)


def enqueue(collection_name: str, repo_url: str, ref: str | None, login: str) -> Job:
    """
    Queues the repo for indexing on behalf of `login`, in one transaction:
      - already queued / running → `login` is added to the people who get it when it finishes;
      - otherwise (new, done or failed) → a fresh queued job.
    Raises QueueFull when too many jobs are waiting.
    """
    with engine.begin() as conn:
        # make sure a row exists, then lock it — two people adding the same repo at once can't race
        conn.execute(
            text(
                "INSERT INTO index_jobs (collection_name, repo_url, ref, status) VALUES (:n, :u, :r, 'new') "
                "ON CONFLICT (collection_name) DO NOTHING"
            ),
            {"n": collection_name, "u": repo_url, "r": ref},
        )
        row = conn.execute(
            text(f"SELECT {_COLUMNS} FROM index_jobs WHERE collection_name = :n FOR UPDATE"), {"n": collection_name}
        ).mappings().one()

        if row["status"] in ACTIVE:
            if login not in (row["requested_by"] or []):
                row = conn.execute(
                    text(
                        f"UPDATE index_jobs SET requested_by = array_append(requested_by, :login) "
                        f"WHERE collection_name = :n RETURNING {_COLUMNS}"
                    ),
                    {"n": collection_name, "login": login},
                ).mappings().one()
            return _job(row)

        waiting = conn.execute(text("SELECT count(*) FROM index_jobs WHERE status = 'queued'")).scalar_one()
        if waiting >= settings.max_queued_jobs:
            raise QueueFull()  # rolls the transaction back, including the placeholder row

        row = conn.execute(
            text(
                f"""
                UPDATE index_jobs SET
                    repo_url = :u, ref = :r, status = 'queued', stage = 'Waiting for another repo to finish…',
                    files = 0, chunks = 0, embedded = 0, error = NULL, commit_sha = NULL,
                    requested_by = ARRAY[CAST(:login AS TEXT)], attempts = 0, worker = NULL,
                    created_at = now(), started_at = NULL, heartbeat_at = NULL, finished_at = NULL
                WHERE collection_name = :n
                RETURNING {_COLUMNS}
                """
            ),
            {"n": collection_name, "u": repo_url, "r": ref, "login": login},
        ).mappings().one()
    wakeup.set()
    return _job(row)


def claim_next(worker: str) -> Job | None:
    """
    Picks the oldest queued job and marks it running — or returns None when there is nothing to do
    or max_parallel_index_jobs jobs are already running somewhere.
    Also recovers jobs whose process died: no heartbeat for job_stale_seconds → queued again,
    or failed once they have used up job_max_attempts.
    """
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _CLAIM_LOCK_KEY})
        conn.execute(
            text(
                """
                UPDATE index_jobs SET
                    status = CASE WHEN attempts >= :max_attempts THEN 'failed' ELSE 'queued' END,
                    stage  = CASE WHEN attempts >= :max_attempts THEN 'Failed' ELSE 'Waiting (the server restarted)…' END,
                    error  = CASE WHEN attempts >= :max_attempts THEN :crashed ELSE NULL END,
                    finished_at = CASE WHEN attempts >= :max_attempts THEN now() ELSE NULL END,
                    embedded = 0, worker = NULL
                WHERE status = 'running'
                  AND coalesce(heartbeat_at, started_at, created_at) < now() - (:stale * interval '1 second')
                """
            ),
            {"max_attempts": settings.job_max_attempts, "crashed": CRASHED_MESSAGE, "stale": settings.job_stale_seconds},
        )
        running = conn.execute(text("SELECT count(*) FROM index_jobs WHERE status = 'running'")).scalar_one()
        if running >= settings.max_parallel_index_jobs:
            return None
        row = conn.execute(
            text(
                f"""
                UPDATE index_jobs SET status = 'running', stage = 'Starting…', attempts = attempts + 1,
                       worker = :w, started_at = now(), heartbeat_at = now()
                WHERE collection_name = (
                    SELECT collection_name FROM index_jobs WHERE status = 'queued' ORDER BY created_at LIMIT 1
                )
                RETURNING {_COLUMNS}
                """
            ),
            {"w": worker},
        ).mappings().first()
    return _job(row) if row else None


_UPDATABLE = {"stage", "files", "chunks", "embedded", "commit_sha"}


def update_job(collection_name: str, **fields) -> None:
    """Progress update from the worker (also counts as a heartbeat)."""
    unknown = set(fields) - _UPDATABLE
    if unknown:
        raise ValueError(f"Can't update job fields {unknown}")
    sets = ", ".join(f"{k} = :{k}" for k in fields)
    with engine.begin() as conn:
        conn.execute(
            text(
                f"UPDATE index_jobs SET {sets}{', ' if sets else ''}heartbeat_at = now() "
                "WHERE collection_name = :_n AND status = 'running'"
            ),
            {**fields, "_n": collection_name},
        )


def heartbeat(collection_name: str) -> None:
    update_job(collection_name)


def finish(collection_name: str, status: str, stage: str, error: str | None = None) -> None:
    if status not in ("done", "failed"):
        raise ValueError(status)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE index_jobs SET status = :s, stage = :stage, error = :e, finished_at = now(), worker = NULL "
                "WHERE collection_name = :n AND status = 'running'"
            ),
            {"s": status, "stage": stage, "e": error, "n": collection_name},
        )


def requested_by(collection_name: str) -> list[str]:
    job = get_job(collection_name)
    return job.requested_by if job else []


class Heartbeat:
    """Keeps a running job's heartbeat fresh from a side thread, even during one long step (a big clone)."""

    def __init__(self, collection_name: str):
        self.collection_name = collection_name
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"heartbeat-{collection_name}")

    def _run(self) -> None:
        while not self._stop.wait(settings.job_heartbeat_seconds):
            try:
                heartbeat(self.collection_name)
            except Exception:  # noqa: BLE001 — a missed beat is harmless; the next one retries
                pass

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)


def wait_for_work(timeout: float) -> None:
    """Sleeps until a job is queued in this process or `timeout` seconds pass."""
    wakeup.wait(timeout)
    wakeup.clear()
