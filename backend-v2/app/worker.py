"""
The indexing worker: takes queued jobs from Postgres and indexes them, one at a time.

Two ways to run it:
  - inside the API process (RUN_INDEXER_IN_API=true, the default — one free Render service):
    main.py starts it in a background thread; new jobs from this process wake it instantly;
  - as its own service, so embedding a big repo never slows down chat for everyone else:
        RUN_INDEXER_IN_API=false   (on the API)
        python -m app.worker       (the worker; same env vars)
Several workers (or API processes) can run at once — claiming is safe across processes, and at most
MAX_PARALLEL_INDEX_JOBS jobs run at the same time in total.
"""

import argparse
import signal
import threading

from app.core.config import settings
from app.core.logging import get_logger, setup_logging
from app.services import jobs
from app.services.indexer import run_index

logger = get_logger(__name__)

MIN_POLL_SECONDS = 2.0


def run_worker(stop: threading.Event, max_idle_seconds: float) -> None:
    """
    Loops until `stop` is set. After finishing a job it immediately looks for the next one; when idle
    it waits for a wake-up (a job queued in this process) or polls with a growing interval up to
    max_idle_seconds — long waits let Neon suspend an idle database.
    """
    me = jobs.worker_id()
    idle = MIN_POLL_SECONDS
    logger.info(f"Index worker {me} started")
    while not stop.is_set():
        try:
            job = jobs.claim_next(me)
        except Exception:
            logger.exception("Could not claim a job (database unreachable?) — retrying")
            job = None
        if job is not None:
            logger.info(f"Worker {me} indexing {job.repo_url} (attempt {job.attempts})")
            with jobs.Heartbeat(job.collection_name):
                run_index(job)
            idle = MIN_POLL_SECONDS
            continue
        jobs.wait_for_work(idle)
        idle = min(idle * 2, max(max_idle_seconds, MIN_POLL_SECONDS))
    logger.info(f"Index worker {me} stopped")


def start_in_background() -> tuple[threading.Thread, threading.Event]:
    """Used by the API process (RUN_INDEXER_IN_API=true)."""
    stop = threading.Event()
    thread = threading.Thread(
        target=run_worker, args=(stop, settings.worker_idle_poll_seconds), daemon=True, name="index-worker"
    )
    thread.start()
    return thread, stop


def main() -> None:
    parser = argparse.ArgumentParser(description="GitHub-GPT indexing worker")
    parser.add_argument(
        "--poll", type=float, default=settings.external_worker_poll_seconds,
        help="longest wait between checks for new jobs, in seconds",
    )  # fmt: skip
    args = parser.parse_args()

    setup_logging()
    from app.services import user_repos
    from app.services.embeddings import get_embedding_model
    from app.services.vectorstore import check_embedding_dimension, ensure_hybrid_search_schema

    jobs.ensure_table()
    user_repos.ensure_table()
    ensure_hybrid_search_schema()
    check_embedding_dimension()
    get_embedding_model()

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: (stop.set(), jobs.wakeup.set()))
    run_worker(stop, args.poll)


if __name__ == "__main__":
    main()
