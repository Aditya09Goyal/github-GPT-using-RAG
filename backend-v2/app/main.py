from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi.errors import RateLimitExceeded

from app.core.config import settings
from app.core.errors import BodySizeLimitMiddleware, RequestIdMiddleware, unhandled_exception_handler
from app.core.logging import setup_logging, get_logger
from app.core.ratelimit import limiter, rate_limit_exceeded_handler
from app.api import routes_auth, routes_chat, routes_history, routes_repo

# Set up logging before anything else happens
setup_logging()
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting GitHub Chat API...")
    logger.info(f"Embedding model: {settings.embedding_model_name} · reranker: {settings.reranker_model or 'off'}")
    from app.services import chats, jobs, user_repos, users
    from app.services.embeddings import get_embedding_model
    from app.services.vectorstore import check_embedding_dimension, ensure_hybrid_search_schema

    user_repos.ensure_table()  # per-user repo lists
    users.ensure_table()  # login revocation (token versions)
    jobs.ensure_table()  # the indexing queue
    chats.ensure_table()  # saved chat history

    # Hybrid search migration: full-text column (backfilled by Postgres, no re-index) + GIN index.
    # Idempotent and never raises — if it can't run, search stays vector-only.
    ensure_hybrid_search_schema()
    check_embedding_dimension()  # refuses to start if the configured model doesn't fit the vector column

    # load the ONNX embedding model now, not on the first question after a (cold) start
    get_embedding_model()

    worker = None
    if settings.run_indexer_in_api:
        from app.worker import start_in_background

        worker = start_in_background()
    else:
        logger.info("Indexing runs in a separate worker process (python -m app.worker)")

    yield

    if worker:
        _thread, stop = worker
        stop.set()
        jobs.wakeup.set()


_docs = settings.api_docs_enabled  # off in production (see config.api_docs)
app = FastAPI(
    title="GitHub Chat API",
    description="RAG pipeline to chat with any GitHub repository",
    version="2.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_credentials=True,  # the login cookie
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Requested-With"],
    expose_headers=["X-Request-ID", "Retry-After"],
)
app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes)
app.add_middleware(RequestIdMiddleware)  # added last = runs first, so every log line has the id

app.include_router(routes_auth.router)
app.include_router(routes_repo.router)
app.include_router(routes_chat.router)
app.include_router(routes_history.router)


@app.get("/health")
def health_check():
    return {"status": "ok"}
