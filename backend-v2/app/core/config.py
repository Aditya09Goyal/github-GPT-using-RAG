from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from app.core.model_defaults import EMBEDDING_MODEL, RERANKER_MODEL


class Settings(BaseSettings):
    """
    Central app configuration.
    Values are loaded from environment variables / .env file automatically.
    Field names map to env var names (case-insensitive).
    """

    # --- LLM (Groq) ---
    groq_api_key: str

    # --- GitHub access ---
    github_token: str | None = (
        None  # optional: only needed for private repos / higher rate limits
    )

    # --- Embedding model ---
    embedding_model_name: str = EMBEDDING_MODEL
    # Text put in front of every QUESTION before embedding it (documents get none).
    # None = the right prefix for the model (arctic-embed / bge expect one), "" = no prefix.
    embedding_query_prefix: str | None = None
    embedding_cache_dir: str = str(
        Path(__file__).resolve().parent.parent.parent / ".cache" / "fastembed"
    )

    # --- Vector store ---
    database_url: str  # Neon connection string (postgresql://...), set in .env

    # --- Repo storage ---
    # outside the project folder: cloning into backend-v2/ made `uvicorn --reload` restart mid-indexing
    repo_clone_dir: str = str(Path(tempfile.gettempdir()) / "ghgpt-repos")

    # --- Chunking ---
    chunk_size: int = 1000
    chunk_overlap: int = 200  # only used by the plain-text splitter; code chunks follow functions / classes

    # --- Limits for big repos (free tier = 512 MB RAM, slow CPU) ---
    max_repo_mb: int = (
        150  # checked on GitHub BEFORE cloning, so huge repos fail in 1 second, not after a long download
    )
    max_files: int = (
        1500  # repos with more indexable files than this are rejected with a clear message
    )
    max_chunks: int = (
        8000  # same idea for total chunks — keeps embedding time and DB size sane
    )
    embed_batch_size: int = (
        64  # chunks embedded + saved per step (smaller = less RAM, more progress updates)
    )

    # --- LLM ---
    llm_model: str = "openai/gpt-oss-120b"  # writes the answers
    llm_reasoning_effort: str = (
        "low"  # gpt-oss thinks before answering; "low" = first token much sooner
    )
    condense_model: str = (
        "openai/gpt-oss-20b"  # only rewrites follow-up questions (small + fast)
    )
    condense_reasoning_effort: str | None = (
        None  # None = auto: "low" for gpt-oss, "none" for qwen (no thinking)
    )
    # Tried in order when the main model fails (429 rate limit, 5xx, outage).
    # Comma-separated Groq models: Groq's rate limits are per model, so another model usually still answers.
    llm_fallback_models: str = "openai/gpt-oss-20b"
    # Optional last resort on ANOTHER provider: any OpenAI-compatible API
    # (OpenRouter: https://openrouter.ai/api/v1, Gemini: https://generativelanguage.googleapis.com/v1beta/openai/).
    fallback_llm_base_url: str | None = None
    fallback_llm_api_key: str | None = None
    fallback_llm_model: str | None = None

    # --- Retrieval ---
    retriever_top_k: int = 8  # chunks given to the LLM for normal questions
    top_k_symbol: int = 6  # questions about one exact identifier / file need fewer, more precise chunks
    # "hybrid" = full-text (exact identifiers like useAuth, PORT) + vector search, merged with
    # Reciprocal Rank Fusion. "vector" = cosine similarity only (the old behaviour).
    search_mode: Literal["hybrid", "vector"] = "hybrid"
    rrf_k: int = (
        60  # RRF constant: score = sum of 1 / (rrf_k + rank) over both ranked lists
    )
    hybrid_candidates: int = (
        40  # how many results each list (keyword, vector) brings into the fusion
    )
    # Relevance cut-off: a chunk is dropped when it matched NO keyword AND its cosine distance
    # to the question is above this (0 = identical, 1 = unrelated). Stops off-topic questions
    # from getting 8 random chunks. Tune it with scripts/eval.py; set to 2 to switch it off.
    max_vector_distance: float = 0.8
    # Test files and changelogs repeat a function's exact name many times (test/res.send.js, History.md),
    # so keyword search ranks them above the code that implements it. Their fused score is multiplied
    # by these weights — unless the question is about tests / changes. 1 = treat them like any file.
    test_file_weight: float = 0.5
    changelog_weight: float = 0.5
    # Cross-encoder re-ranking of the fused results. It reads the question and each chunk together,
    # so it orders them much better than either search alone — but it needs ~100 MB more RAM.
    # Measured peak of one process: API + embedding model + reranker ≈ 410 MB (fits 512 MB), but
    # with indexing running in the same process too ≈ 510-610 MB (doesn't). So by default (None = auto)
    # it is on only when indexing runs in a separate worker (RUN_INDEXER_IN_API=false).
    # true / false forces it (true is fine on instances with 1 GB+).
    reranker_model: str = RERANKER_MODEL  # "" = never rerank
    reranker_enabled: bool | None = None
    rerank_candidates: int = 20  # how many fused results are re-scored; the best top_k are kept

    # --- Conversation memory ---
    history_max_messages: int = (
        6  # how many earlier messages (user + assistant) the LLM sees
    )
    history_max_chars: int = (
        1500  # long earlier answers are cut to this length to save tokens
    )

    # --- Indexing jobs (stored in Postgres, so they survive restarts) ---
    # True: the API process runs the indexing worker itself (one free Render service).
    # False: run `python -m app.worker` as its own service, so indexing never slows down chat.
    run_indexer_in_api: bool = True
    max_parallel_index_jobs: int = 1  # across ALL processes — two at once would blow 512 MB RAM
    max_queued_jobs: int = 20
    job_heartbeat_seconds: int = 15  # a running job proves it is alive this often
    job_stale_seconds: int = 180  # no heartbeat for this long = the process died → retry or fail
    job_max_attempts: int = 2  # a repo that kills the server twice is marked failed
    # How often an idle worker checks for new jobs. The in-API worker is woken instantly by new jobs,
    # so it can wait long (lets Neon suspend the idle database). A separate worker can only poll.
    worker_idle_poll_seconds: int = 600
    external_worker_poll_seconds: int = 5

    # --- Login with GitHub (OAuth App: github.com/settings/developers) ---
    github_client_id: str | None = None
    github_client_secret: str | None = None
    jwt_secret: str = Field(
        min_length=32
    )  # REQUIRED — no default, so the app won't start without a real secret
    jwt_expire_hours: int = 4  # login lasts 4 hours, then sign in with GitHub again
    # The PUBLIC address of this API as the browser sees it. GitHub sends users back to
    # <backend_url>/auth/github/callback, and the login cookie is scoped to its path.
    # Behind the frontend's /api proxy (recommended) this is e.g. https://my-app.vercel.app/api
    backend_url: str = "http://localhost:8000"
    frontend_url: str = "http://localhost:3000"  # where we send users after login

    # --- Login cookie ---
    auth_cookie_name: str = "ghgpt_session"
    # "lax" when the frontend reaches the API on the same site (the /api proxy).
    # "none" only if the browser calls the API on another site directly — Safari and Firefox
    # block or partition such third-party cookies, so login won't stick there.
    auth_cookie_samesite: Literal["lax", "strict", "none"] = "lax"

    # --- Rate limits (slowapi, per signed-in user; "N/period", several separated by ";") ---
    rate_limit_chat: str = "10/minute;150/day"
    rate_limit_index: str = "5/minute;30/day"
    rate_limit_auth: str = "20/minute"  # per IP, login endpoints
    rate_limit_chat_save: str = "60/minute"  # saving chat history (once per answer / thumbs click)
    # memory:// = per process. With several processes use a shared store, e.g. redis://host:6379
    rate_limit_storage_uri: str = "memory://"

    # --- Request size ---
    max_request_bytes: int = 256_000  # bodies larger than this are refused before they are read

    # --- API docs (/docs, /redoc, /openapi.json) ---
    # None = auto: on when the API runs on this machine (BACKEND_URL on localhost), off in production,
    # so strangers don't get a ready-made map of every endpoint. true / false forces it either way.
    api_docs: bool | None = None

    # --- CORS ---
    cors_origins: str = "http://localhost:5173,http://localhost:3000"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def cookie_secure(self) -> bool:
        """Secure cookies whenever the API is served over https (always in production)."""
        return urlparse(self.backend_url).scheme == "https"

    @property
    def api_docs_enabled(self) -> bool:
        if self.api_docs is not None:
            return self.api_docs
        return urlparse(self.backend_url).hostname in {"localhost", "127.0.0.1", "::1"}

    @property
    def cookie_path(self) -> str:
        """The API's path prefix as the browser sees it ("/api" behind the proxy, "/" otherwise)."""
        return urlparse(self.backend_url).path.rstrip("/") or "/"


# Singleton instance — import this everywhere else instead of re-instantiating Settings()
settings = Settings()
