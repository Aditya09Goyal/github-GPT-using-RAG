import re

from fastapi import APIRouter, Depends, HTTPException, Request

from app.core.auth import current_user
from app.core.config import settings
from app.core.logging import get_logger
from app.core.ratelimit import limiter
from app.schemas.repo import COLLECTION_NAME_PATTERN, IndexJobStatus, IndexRepoRequest
from app.services import chats, jobs, user_repos
from app.services.indexer import collection_name_for
from app.services.vectorstore import collection_exists, delete_collection

logger = get_logger(__name__)
router = APIRouter(prefix="/repos", tags=["repos"])

_NAME = re.compile(COLLECTION_NAME_PATTERN)


def _check_name(collection_name: str) -> None:
    if not _NAME.match(collection_name):
        raise HTTPException(status_code=404, detail="Repo not found.")


@router.get("")
def my_repos(user: dict = Depends(current_user)):
    """
    The signed-in user's own repo list (what their sidebar shows).
    """
    return [
        {
            "name": r["collection_name"],
            "url": r["repo_url"],
            "ref": r["ref"],
            "files": r["files"],
            "chunks": r["chunks"],
            "indexed_at": r["indexed_at"].isoformat() if r["indexed_at"] else None,
            "commit_sha": r["commit_sha"],
        }
        for r in user_repos.list_repos(user["sub"])
    ]


@router.post("", response_model=IndexJobStatus, status_code=202)
@limiter.limit(settings.rate_limit_index)
def index_repo(request: Request, body: IndexRepoRequest, user: dict = Depends(current_user)):
    """
    Adds a repo (at a branch / tag / commit, if `ref` is given) to the signed-in user's list,
    indexing it in the background if needed (202).
    Poll GET /repos/{collection_name}/status until status is "done" or "failed".
    If someone already indexed this repo, it's linked instantly (the vectors are shared).
    With force=true it is re-indexed — only files that changed since the last index are embedded again.
    """
    name = collection_name_for(body.repo_url, body.ref)
    login = user["sub"]

    job = jobs.get_job(name)
    if job and job.status in jobs.ACTIVE:
        return jobs.enqueue(name, body.repo_url, body.ref, login).to_dict()  # you get it too when it finishes

    if collection_exists(name) and not body.force:
        files, chunks, sha = user_repos.known_stats(name)
        user_repos.add_repo(login, name, body.repo_url, files, chunks, sha, body.ref)
        return IndexJobStatus(
            collection_name=name,
            repo_url=body.repo_url,
            ref=body.ref,
            status="done",
            stage="Done",
            files=files,
            chunks=chunks,
            embedded=chunks,
            started_at=0,
            commit_sha=sha,
        )

    try:
        job = jobs.enqueue(name, body.repo_url, body.ref, login)
    except jobs.QueueFull:
        raise HTTPException(
            status_code=503,
            detail="Too many repos are waiting to be indexed — try again in a few minutes.",
        )
    return job.to_dict()


@router.get("/{collection_name}/status", response_model=IndexJobStatus)
def index_status(collection_name: str, user: dict = Depends(current_user)):
    """
    Progress of an indexing job — only for people who asked for this repo or already have it.
    Anyone else gets 404, so the endpoint doesn't reveal which repos are indexed.
    """
    _check_name(collection_name)
    login = user["sub"]
    job = jobs.get_job(collection_name)
    if job and (login in job.requested_by or user_repos.has_repo(login, collection_name)):
        return job.to_dict()

    repo = user_repos.get_repo(login, collection_name)
    if repo and collection_exists(collection_name):
        return IndexJobStatus(
            collection_name=collection_name,
            repo_url=repo["repo_url"],
            ref=repo["ref"],
            status="done",
            stage="Done",
            files=repo["files"],
            chunks=repo["chunks"],
            embedded=repo["chunks"],
            started_at=0,
            commit_sha=repo["commit_sha"],
        )
    raise HTTPException(status_code=404, detail="No indexing job found for this repo.")


@router.delete("/{collection_name}", status_code=204)
def remove_repo(collection_name: str, user: dict = Depends(current_user)):
    """
    Removes the repo from YOUR list, and your saved chat with it.
    The vectors are deleted only when no user has it anymore.
    """
    _check_name(collection_name)
    if not user_repos.has_repo(user["sub"], collection_name):
        raise HTTPException(status_code=404, detail="This repo isn't in your list.")
    if jobs.is_active(collection_name):
        raise HTTPException(status_code=409, detail="This repo is still being indexed.")
    chats.delete_chat(user["sub"], collection_name)
    if user_repos.remove_repo(user["sub"], collection_name) == 0:
        delete_collection(collection_name)
