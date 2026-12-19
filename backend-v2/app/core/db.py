from sqlalchemy import create_engine

from app.core.config import settings


def sqlalchemy_url(url: str) -> str:
    """
    Neon gives a URL starting with postgresql:// (or postgres://).
    SQLAlchemy needs to be told to use the psycopg (v3) driver.
    """
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


# One shared connection pool for the whole app (vectors, users, repos, jobs).
# pool_pre_ping: Neon suspends idle databases, so check a connection is alive before using it.
engine = create_engine(
    sqlalchemy_url(settings.database_url),
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=5,
)
