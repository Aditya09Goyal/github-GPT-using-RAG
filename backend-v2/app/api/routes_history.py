"""
GET / PUT /chats/{collection_name} — the signed-in user's saved chat with one of their repos.
"""

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.routes_repo import _check_name
from app.core.auth import current_user
from app.core.config import settings
from app.core.ratelimit import limiter
from app.schemas.chat import SaveChatRequest, SavedChat
from app.services import chats, user_repos

router = APIRouter(prefix="/chats", tags=["chats"])


def _require_repo(login: str, collection_name: str) -> None:
    _check_name(collection_name)
    if not user_repos.has_repo(login, collection_name):
        raise HTTPException(status_code=404, detail="This repo isn't in your list.")


@router.get("/{collection_name}", response_model=SavedChat, response_model_exclude_defaults=True)
def get_chat(collection_name: str, user: dict = Depends(current_user)):
    """The saved chat (oldest message first); empty when nothing was saved yet."""
    _require_repo(user["sub"], collection_name)
    messages, updated_at = chats.get_chat(user["sub"], collection_name)
    return {"messages": messages, "updated_at": updated_at}


@router.put("/{collection_name}")
@limiter.limit(settings.rate_limit_chat_save)
def save_chat(
    request: Request, collection_name: str, body: SaveChatRequest, user: dict = Depends(current_user)
):
    """Replaces the saved chat with these messages (an empty list deletes it)."""
    _require_repo(user["sub"], collection_name)
    updated_at = chats.save_chat(
        user["sub"], collection_name, [m.model_dump(exclude_defaults=True) for m in body.messages]  # only fields that are set
    )
    return {"updated_at": updated_at}
