import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.core.auth import current_user
from app.core.config import settings
from app.core.errors import public_message
from app.core.logging import get_logger
from app.core.ratelimit import limiter
from app.schemas.chat import ChatRequest, ChatResponse
from app.services import jobs, user_repos
from app.services.rag_chain import answer_question, stream_answer
from app.services.vectorstore import is_current_model

logger = get_logger(__name__)
router = APIRouter(prefix="/chat", tags=["chat"])

UPGRADING = (
    "This repo was indexed with an older version of the search pipeline, so it is being re-indexed now "
    "(only takes a moment for small repos). Ask again in a minute or two."
)


def _ensure_collection(collection_name: str, login: str) -> None:
    in_list, has_vectors, model = user_repos.access(login, collection_name)
    if not in_list:
        raise HTTPException(status_code=403, detail="This repo isn't in your list — add it first.")
    if not has_vectors:
        raise HTTPException(
            status_code=404,
            detail="This repo isn't indexed (yet) — add it again from the sidebar.",
        )
    if not is_current_model(model):
        # its vectors come from another embedding model — searching them with the current one would
        # return nonsense. Queue a re-index for this user (no-op if one is already running).
        repo = user_repos.get_repo(login, collection_name)
        if repo:
            try:
                jobs.enqueue(collection_name, repo["repo_url"], repo["ref"], login)
            except jobs.QueueFull:
                pass
        raise HTTPException(status_code=409, detail=UPGRADING)


@router.post("", response_model=ChatResponse)
@limiter.shared_limit(settings.rate_limit_chat, scope="chat")  # one budget for both chat routes
def chat(request: Request, body: ChatRequest, user: dict = Depends(current_user)):
    """
    Answers a question about an already-indexed repo.
    """
    _ensure_collection(body.collection_name, user["sub"])

    try:
        result = answer_question(body.question, body.collection_name, body.history)
        return ChatResponse(answer=result["answer"], sources=result["sources"], citations=result["citations"])
    except Exception:
        logger.exception(f"Failed to answer question for collection {body.collection_name}")
        raise HTTPException(status_code=500, detail=public_message("Couldn't answer that"))


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.post("/stream")
@limiter.shared_limit(settings.rate_limit_chat, scope="chat")  # one budget for both chat routes
def chat_stream(request: Request, body: ChatRequest, user: dict = Depends(current_user)):
    """
    Same as POST /chat, but streams the answer as Server-Sent Events:
      event: sources  data: {"sources": [...], "citations": [{"path", "start_line", "end_line"}, ...]}
      event: token    data: {"content": "..."}   (repeated)
      event: done     data: {}
      event: error    data: {"detail": "..."}    (instead of done, if something fails mid-way)
    A comment line (": ...") is sent first, so proxies see the first byte at once.
    """
    _ensure_collection(body.collection_name, user["sub"])

    def events():
        yield ": stream open\n\n"
        try:
            for item in stream_answer(body.question, body.collection_name, body.history):
                kind = item.pop("type")
                yield _sse(kind, item)
            yield _sse("done", {})
        except Exception:
            logger.exception(f"Streaming failed for collection {body.collection_name}")
            yield _sse("error", {"detail": public_message("Couldn't finish the answer")})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        # no-transform / X-Accel-Buffering stop proxies from buffering the stream into one chunk
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
