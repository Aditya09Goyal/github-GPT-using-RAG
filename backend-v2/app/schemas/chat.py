from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.repo import COLLECTION_NAME_PATTERN

# Upper bounds so a single request can't make the server parse and hold megabytes of text.
# The frontend sends at most 10 earlier messages, each cut to 4,000 characters; the backend
# trims history further before it reaches the LLM (history_max_messages / history_max_chars).
MAX_QUESTION_CHARS = 4000
MAX_HISTORY_MESSAGES = 20
MAX_TURN_CHARS = 8000


class ChatTurn(BaseModel):
    """
    One earlier message in the conversation, sent back by the client
    so follow-up questions ("and where is that called?") can be understood.
    """
    role: Literal["user", "assistant"]
    content: str = Field(..., max_length=MAX_TURN_CHARS)


class ChatRequest(BaseModel):
    """
    What the client sends to ask a question about an already-indexed repo.
    """
    question: str = Field(
        ..., min_length=1, max_length=MAX_QUESTION_CHARS, description="The user's question about the repo"
    )
    collection_name: str = Field(..., pattern=COLLECTION_NAME_PATTERN, description="Which indexed repo to query")
    history: list[ChatTurn] = Field(
        default_factory=list,
        max_length=MAX_HISTORY_MESSAGES,
        description="Earlier messages in this chat, oldest first. Only the most recent few are used.",
    )


class Citation(BaseModel):
    """
    One file region an answer was grounded in, e.g. app/auth.py lines 12-40 (1-based, inclusive).
    Lines are None for repos indexed before line numbers were recorded (re-index to get them).
    """
    path: str
    start_line: int | None = None
    end_line: int | None = None


class ChatResponse(BaseModel):
    """
    What we send back: the answer plus which files (sources) and exact
    line ranges (citations) it was grounded in.
    """
    answer: str
    sources: list[str]
    citations: list[Citation] = Field(default_factory=list)


# ---------- saved chat history (so a chat follows the user to any device) ----------
# The frontend keeps the last 60 messages of each chat and trims the oldest until the request
# fits well under max_request_bytes (256 KB), so these limits are never hit by the app itself.
MAX_SAVED_MESSAGES = 60
MAX_SAVED_CONTENT_CHARS = 20_000  # one message (answers can be long)
MAX_SAVED_REFS = 40  # sources / citations per answer
MAX_PATH_CHARS = 500


class SavedCitation(BaseModel):
    path: str = Field(..., max_length=MAX_PATH_CHARS)
    start_line: int | None = Field(default=None, ge=0)
    end_line: int | None = Field(default=None, ge=0)


class SavedMessage(BaseModel):
    """One chat message as the frontend stores it (unknown fields are dropped)."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1, max_length=64)
    role: Literal["user", "assistant"]
    content: str = Field(..., max_length=MAX_SAVED_CONTENT_CHARS)
    sources: list[Annotated[str, Field(max_length=MAX_PATH_CHARS)]] = Field(
        default_factory=list, max_length=MAX_SAVED_REFS
    )
    citations: list[SavedCitation] = Field(default_factory=list, max_length=MAX_SAVED_REFS)
    feedback: Literal["up", "down"] | None = None
    error: bool = False
    ms: float | None = Field(default=None, ge=0, le=3_600_000)  # how long the answer took


class SaveChatRequest(BaseModel):
    """The whole chat with one repo, oldest message first. An empty list deletes it."""

    messages: list[SavedMessage] = Field(..., max_length=MAX_SAVED_MESSAGES)


class SavedChat(BaseModel):
    messages: list[SavedMessage]
    updated_at: str | None = None  # ISO time of the last save; None = never saved
