"""
Indexes one repo (one job from the queue).

Re-indexing is incremental: every chunk stores the sha256 of its file, so after cloning the new version
only files whose hash changed (or that are new) are chunked and embedded again. Chunks of unchanged
files are copied — embedding included — straight from the current index inside Postgres. If the commit
didn't change at all, nothing is done. A full re-index happens only when the old index was built with
another embedding model / chunker version (or before file hashes were recorded).

Either way the new index is built in "<name>__tmp" and swapped in atomically at the end, so the old
version keeps answering questions until the new one is complete, and a crash never leaves half an index.
"""

import hashlib
import re

from app.core.config import settings
from app.core.errors import UserFacingError, new_error_id
from app.core.logging import get_logger
from app.services import jobs, user_repos
from app.services.chunker import Chunk, chunk_files, file_hash
from app.services.github_loader import clone_repo, collect_files, get_commit_sha, remove_clone
from app.services.overview import OVERVIEW_SOURCE, build_overview, github_api, owner_repo
from app.services.vectorstore import (
    add_chunks_to_store,
    collection_metadata,
    copy_chunks,
    delete_collection,
    ensure_tmp_collection,
    index_info,
    rename_collection,
)

logger = get_logger(__name__)


class RepoTooLarge(UserFacingError):
    pass


def collection_name_for(repo_url: str, ref: str | None = None) -> str:
    """
    Server decides the collection name, so two different repos (or versions) can never share one.
    Example: github.com/foo/bar-baz           -> foo-bar-baz-cd6ffb27
             github.com/foo/bar-baz @ v2.0    -> foo-bar-baz-v2-0-1a2b3c4d
    Owner and repo are case-insensitive on GitHub; refs are not.
    """
    owner, repo = owner_repo(repo_url)
    canonical = f"{owner}/{repo}".lower()
    if ref:
        canonical = f"{canonical}@{ref}"
    slug = re.sub(r"[^a-z0-9]+", "-", canonical.lower()).strip("-")[:50].strip("-")
    short_hash = hashlib.sha256(canonical.encode()).hexdigest()[:8]
    return f"{slug}-{short_hash}"


def _check_size(repo_url: str) -> None:
    owner, repo = owner_repo(repo_url)
    meta = github_api(f"/repos/{owner}/{repo}")
    if not meta:
        # GitHub didn't answer (rate limit, repo missing or private) — never assume size 0
        raise RepoTooLarge(
            "Couldn't check this repo on GitHub right now (GitHub limit reached, or the repo "
            "doesn't exist / isn't public). Try again in a few minutes."
        )
    size_mb = (meta.get("size") or 0) / 1024  # GitHub reports KB
    if size_mb > settings.max_repo_mb:
        raise RepoTooLarge(
            f"This repo is about {size_mb:.0f} MB — too big for the free server (limit {settings.max_repo_mb} MB). "
            "Try a smaller repo."
        )


def _give_to_requesters(job: jobs.Job, files: int, chunks: int, sha: str) -> None:
    user_repos.set_index_stats(job.collection_name, sha, files, chunks)  # users who already had it
    for login in jobs.requested_by(job.collection_name):
        user_repos.add_repo(login, job.collection_name, job.repo_url, files, chunks, sha, job.ref)


def run_index(job: jobs.Job) -> None:
    """Runs one claimed job to the end: marks it done or failed. Never raises."""
    name = job.collection_name
    tmp = f"{name}__tmp"
    repo_path = None
    try:
        jobs.update_job(name, stage="Checking repository size…")
        _check_size(job.repo_url)

        jobs.update_job(name, stage="Downloading repository…")
        delete_collection(tmp)  # leftovers from a crashed earlier run
        repo_path = clone_repo(job.repo_url, name, job.ref)
        sha = get_commit_sha(repo_path)  # remember exactly which version we index
        jobs.update_job(name, commit_sha=sha)

        previous = index_info(name)
        if previous and previous.reusable and previous.commit_sha == sha:
            files_count, chunks_count, _ = user_repos.known_stats(name)
            if not files_count:  # nobody has it listed any more — count from the index itself
                files_count = len(previous.files)
                chunks_count = sum(previous.chunk_counts.values()) + 1  # + overview
            _give_to_requesters(job, files_count, chunks_count, sha)
            jobs.update_job(name, files=files_count, chunks=chunks_count, embedded=chunks_count)
            jobs.finish(name, "done", "Already up to date")
            logger.info(f"{job.repo_url}: commit {sha[:7]} is already indexed — nothing to do")
            return

        jobs.update_job(name, stage="Scanning files…")
        files = collect_files(repo_path)
        if not files:
            raise RepoTooLarge("No indexable files found in this repository.")
        if len(files) > settings.max_files:
            raise RepoTooLarge(
                f"This repo has {len(files)} code files — the free server can index up to {settings.max_files}. "
                "Try a smaller repo."
            )

        # incremental: which files are byte-for-byte the same as in the current index?
        rel = {f: f.relative_to(repo_path).as_posix() for f in files}
        reuse: list[str] = []
        if previous and previous.reusable:
            for f in files:
                path = rel[f]
                if previous.files.get(path) and previous.files[path] == file_hash(f):
                    reuse.append(path)
        reuse_set = set(reuse)
        changed = [f for f in files if rel[f] not in reuse_set]
        reused_chunks = sum(previous.chunk_counts.get(p, 0) for p in reuse) if previous else 0

        jobs.update_job(
            name,
            stage=f"Splitting {len(changed)} changed files into chunks…" if reuse else "Splitting code into chunks…",
            files=len(files),
        )
        chunks = chunk_files(changed, repo_path)
        if reused_chunks + len(chunks) > settings.max_chunks:
            raise RepoTooLarge(
                f"This repo is too big to index on the free server (more than {settings.max_chunks} chunks). "
                "Try a smaller repo."
            )

        jobs.update_job(name, stage="Reading repo info from GitHub…")
        overview = Chunk(text=build_overview(job.repo_url, repo_path, files, job.ref), source_path=OVERVIEW_SOURCE, chunk_index=0)
        to_embed = [overview] + chunks

        metadata = collection_metadata(sha, job.ref)
        ensure_tmp_collection(tmp, metadata)
        if reuse:
            jobs.update_job(name, stage=f"Reusing {len(reuse)} unchanged files…")
            copied = copy_chunks(name, tmp, reuse)
            logger.info(f"Reused {copied} chunks of {len(reuse)} unchanged files; embedding {len(to_embed)} new chunks")

        jobs.update_job(name, stage="Embedding chunks…", chunks=len(to_embed), embedded=0)
        add_chunks_to_store(
            to_embed, tmp, on_progress=lambda n: jobs.update_job(name, embedded=n), metadata=metadata
        )

        rename_collection(tmp, name)
        total_chunks = reused_chunks + len(to_embed)
        _give_to_requesters(job, len(files), total_chunks, sha)
        jobs.finish(name, "done", "Done")
        logger.info(
            f"Indexed {job.repo_url}{f' @ {job.ref}' if job.ref else ''} → '{name}' "
            f"({len(files)} files, {total_chunks} chunks, {len(to_embed)} embedded, {len(reuse)} files reused)"
        )

    except UserFacingError as e:
        delete_collection(tmp)
        jobs.finish(name, "failed", "Failed", error=str(e))
    except Exception:
        error_id = new_error_id()
        logger.exception(f"Failed to index repo {job.repo_url} (id: {error_id})")
        delete_collection(tmp)
        jobs.finish(
            name, "failed", "Failed",
            error=f"Indexing failed because of a server error — please try again (id: {error_id}).",
        )  # fmt: skip
    finally:
        if repo_path is not None:
            try:
                remove_clone(repo_path)
            except Exception:
                logger.warning(f"Could not delete clone at {repo_path}")
