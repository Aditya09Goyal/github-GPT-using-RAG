import re
import threading
import time
from dataclasses import dataclass, field

from langchain_postgres import PGVector
from langchain_core.documents import Document
from sqlalchemy import text

from app.core.config import settings
from app.core.db import engine
from app.core.logging import get_logger
from app.core.model_defaults import LEGACY_EMBEDDING_MODEL
from app.services.embeddings import embedding_dim, get_embedding_model
from app.services.chunker import CHUNKER_VERSION, Chunk

logger = get_logger(__name__)

EMBEDDING_DIM = embedding_dim()  # e.g. 384 for snowflake-arctic-embed-xs (read from fastembed, no download)

_engine = engine  # kept under its old name for existing imports / tests

# Building a PGVector runs CREATE EXTENSION + create tables + create collection against the DB,
# so it is built once per collection and reused (was 2-3 times per question before).
_stores: dict[str, PGVector] = {}
# Overview chunks cached for a short time only: with several processes, another one may have
# re-indexed the repo, and this process can't see that happen.
OVERVIEW_CACHE_SECONDS = 60
_overviews: dict[str, tuple[Document | None, float]] = {}
_cache_lock = threading.Lock()

OVERVIEW_SOURCE = "__overview__"

# ---------- Full-text (keyword) search column ----------
#
# Postgres' default text parser keeps "auth.py", "settings.database" and whole paths as single tokens
# and never splits camelCase, so plain to_tsvector(document) misses most code identifiers.
# The chunk text is normalised first (the query side, retriever.keyword_query, follows the same rules):
#   1) every run of non-alphanumeric characters becomes a space → snake_case, dotted names and paths
#      split into words ("MAX_FILE_BYTES" → max file bytes, "auth.py" → auth py)
#   2) the same text again with camelCase / PascalCase split, appended → "useAuth" is indexed both as
#      useauth (exact identifier) and as use + auth (its parts)
# 'simple' = lowercase only: no stemming and no stop words, which would mangle identifiers.
# It is a STORED GENERATED column, so Postgres fills it for existing rows when the column is added
# (no re-index needed) and keeps it up to date on every insert (no change to how PGVector writes rows).
TSV_COLUMN = "document_tsv"
_WORDS = r"regexp_replace(coalesce(document, ''), '[^A-Za-z0-9]+', ' ', 'g')"
_CAMEL_SPLIT = (
    rf"regexp_replace(regexp_replace({_WORDS}, '([a-z0-9])([A-Z])', '\1 \2', 'g'), "
    r"'([A-Z])([A-Z][a-z])', '\1 \2', 'g')"
)
TSV_EXPRESSION = f"to_tsvector('simple', {_WORDS}) || to_tsvector('simple', {_CAMEL_SPLIT})"

_schema_lock = threading.Lock()
_hybrid_ready = False
_hybrid_failed_at = 0.0  # after a failed setup, try again at most every few minutes
_HYBRID_RETRY_SECONDS = 300


def _forget(*names: str) -> None:
    """Drop cached store/overview after a collection is deleted, renamed or re-indexed."""
    with _cache_lock:
        for n in names:
            _stores.pop(n, None)
            _overviews.pop(n, None)


def collection_metadata(commit_sha: str | None = None, ref: str | None = None) -> dict:
    """
    Saved on the collection when it is created: what built this index. A repo whose model or chunker
    differs from the current ones can't be searched with the current model / reused by incremental
    re-indexing — it gets fully re-indexed instead.
    """
    return {
        "embedding_model": settings.embedding_model_name,
        "chunker_version": CHUNKER_VERSION,
        "commit_sha": commit_sha,
        "ref": ref,
    }


def is_current_model(model: str | None) -> bool:
    """model = a collection's recorded embedding model (None = indexed before it was recorded)."""
    return (model or LEGACY_EMBEDDING_MODEL).lower() == settings.embedding_model_name.lower()


def get_vectorstore(collection_name: str, metadata: dict | None = None) -> PGVector:
    """
    Returns a pgvector-backed store for one repo (cached per collection).
    All repos live in the same two tables (langchain_pg_collection, langchain_pg_embedding);
    collection_name keeps each repo's chunks separate. `metadata` is only used when the
    collection doesn't exist yet.
    """
    store = _stores.get(collection_name)
    if store is None:
        with _cache_lock:
            store = _stores.get(collection_name)
            if store is None:
                store = PGVector(
                    embeddings=get_embedding_model(),
                    collection_name=collection_name,
                    connection=_engine,
                    embedding_length=EMBEDDING_DIM,
                    use_jsonb=True,
                    collection_metadata=metadata or collection_metadata(),
                )
                _stores[collection_name] = store
    return store


def get_overview_doc(collection_name: str) -> Document | None:
    """
    The repo overview chunk, fetched with one plain SQL query (no embedding, no vector search)
    and cached in memory for a minute. Repos indexed before the overview existed return None.
    """
    hit = _overviews.get(collection_name)
    if hit and time.monotonic() - hit[1] < OVERVIEW_CACHE_SECONDS:
        return hit[0]
    query = text(
        """
        SELECT e.document, e.cmetadata
        FROM langchain_pg_embedding e
        JOIN langchain_pg_collection c ON c.uuid = e.collection_id
        WHERE c.name = :name AND e.cmetadata->>'source' = :source
        LIMIT 1
        """
    )
    with _engine.connect() as conn:
        row = conn.execute(query, {"name": collection_name, "source": OVERVIEW_SOURCE}).first()
    doc = Document(page_content=row[0], metadata=dict(row[1] or {})) if row else None
    with _cache_lock:
        _overviews[collection_name] = (doc, time.monotonic())
    return doc


def ensure_hybrid_search_schema() -> bool:
    """
    Idempotent migration for hybrid search, run at startup (and after the first index on a fresh DB):
      - adds the generated tsvector column (Postgres backfills existing rows itself — no re-index)
      - adds a GIN index on it
    Returns True when keyword search is usable. Never raises: on failure search stays vector-only.
    """
    global _hybrid_ready, _hybrid_failed_at
    if _hybrid_ready:
        return True
    if _hybrid_failed_at and time.monotonic() - _hybrid_failed_at < _HYBRID_RETRY_SECONDS:
        return False

    with _schema_lock:
        if _hybrid_ready:
            return True
        try:
            with _engine.begin() as conn:
                if conn.execute(text("SELECT to_regclass('langchain_pg_embedding')")).scalar() is None:
                    # fresh database: PGVector creates the table when the first repo is indexed,
                    # and add_chunks_to_store runs this again then
                    logger.info("Hybrid search: embeddings table doesn't exist yet — will set up after the first index.")
                    return False

                has_column = conn.execute(
                    text(
                        """
                        SELECT EXISTS (
                            SELECT 1 FROM pg_attribute
                            WHERE attrelid = 'langchain_pg_embedding'::regclass
                              AND attname = :col AND NOT attisdropped
                        )
                        """
                    ),
                    {"col": TSV_COLUMN},
                ).scalar()

                if not has_column:
                    t0 = time.perf_counter()
                    logger.info("Hybrid search: adding the full-text column and backfilling existing chunks…")
                    conn.execute(
                        text(
                            f"ALTER TABLE langchain_pg_embedding ADD COLUMN IF NOT EXISTS {TSV_COLUMN} "
                            f"tsvector GENERATED ALWAYS AS ({TSV_EXPRESSION}) STORED"
                        )
                    )
                    logger.info(f"Hybrid search: column added in {time.perf_counter() - t0:.1f} s")

                conn.execute(
                    text(
                        f"CREATE INDEX IF NOT EXISTS ix_langchain_pg_embedding_{TSV_COLUMN} "
                        f"ON langchain_pg_embedding USING gin ({TSV_COLUMN})"
                    )
                )
            _hybrid_ready = True
            _hybrid_failed_at = 0.0
            logger.info("Hybrid search ready (full-text + vector, RRF).")
            return True
        except Exception:
            _hybrid_failed_at = time.monotonic()
            logger.exception("Could not set up hybrid search — falling back to vector-only search.")
            return False


def _query_vector(query: str) -> str:
    return "[" + ",".join(f"{x:.7f}" for x in get_embedding_model().embed_query(query)) + "]"


def _to_documents(rows) -> list[Document]:
    return [Document(page_content=r[0], metadata=dict(r[1] or {})) for r in rows]


def similarity_search(collection_name: str, query: str, k: int) -> list[Document]:
    """
    Top-k cosine search in ONE SQL round trip (same ordering as PGVector's default cosine search).
    Going through PGVector here cost extra round trips per question (collection lookup, and on the
    first question for a repo also CREATE EXTENSION / tables / collection) — slow against a remote DB.
    The overview chunk is skipped: it is always added to the context separately.
    """
    sql = text(
        """
        SELECT e.document, e.cmetadata
        FROM langchain_pg_embedding e
        JOIN langchain_pg_collection c ON c.uuid = e.collection_id
        WHERE c.name = :name AND e.cmetadata->>'source' IS DISTINCT FROM :overview
        ORDER BY e.embedding <=> CAST(:vec AS vector)
        LIMIT :k
        """
    )
    params = {"name": collection_name, "vec": _query_vector(query), "k": k, "overview": OVERVIEW_SOURCE}
    with _engine.connect() as conn:
        rows = conn.execute(sql, params).all()
    return _to_documents(rows)


# Both ranked lists are built and fused with Reciprocal Rank Fusion inside one statement:
#   score(chunk) = 1 / (rrf_k + rank in vector list) + 1 / (rrf_k + rank in keyword list)
# A chunk missing from one list just gets nothing from it. RRF only looks at ranks, so the very
# different scales of cosine distance and ts_rank never have to be compared.
_HYBRID_SQL = text(
    f"""
    WITH coll AS (
        SELECT uuid FROM langchain_pg_collection WHERE name = :name
    ),
    vec AS (
        SELECT e.id,
               ROW_NUMBER() OVER (ORDER BY e.embedding <=> CAST(:vec AS vector)) AS rnk,
               e.embedding <=> CAST(:vec AS vector) AS dist
        FROM langchain_pg_embedding e
        WHERE e.collection_id = (SELECT uuid FROM coll)
          AND e.cmetadata->>'source' IS DISTINCT FROM :overview
        ORDER BY e.embedding <=> CAST(:vec AS vector)
        LIMIT :pool
    ),
    kw AS (
        SELECT e.id, ROW_NUMBER() OVER (ORDER BY ts_rank(e.{TSV_COLUMN}, q.tsq) DESC, e.id) AS rnk
        FROM langchain_pg_embedding e, to_tsquery('simple', :tsq) AS q(tsq)
        WHERE e.collection_id = (SELECT uuid FROM coll)
          AND e.cmetadata->>'source' IS DISTINCT FROM :overview
          AND e.{TSV_COLUMN} @@ q.tsq
        ORDER BY rnk
        LIMIT :pool
    ),
    fused AS (
        SELECT id, SUM(1.0 / (:rrf_k + rnk)) AS score
        FROM (SELECT id, rnk FROM vec UNION ALL SELECT id, rnk FROM kw) ranked
        GROUP BY id
    ),
    weighted AS (
        SELECT f.id, f.score * CASE
                 WHEN e.cmetadata->>'source' ~* :test_re THEN :test_w
                 WHEN e.cmetadata->>'source' ~* :log_re THEN :log_w
                 ELSE 1.0 END AS score
        FROM fused f JOIN langchain_pg_embedding e ON e.id = f.id
    )
    SELECT e.document, e.cmetadata, w.score, v.rnk AS vector_rank, k.rnk AS keyword_rank, v.dist AS vector_distance
    FROM weighted w
    JOIN langchain_pg_embedding e ON e.id = w.id
    LEFT JOIN vec v ON v.id = w.id
    LEFT JOIN kw k ON k.id = w.id
    ORDER BY w.score DESC, v.rnk NULLS LAST, k.rnk NULLS LAST
    LIMIT :k
    """
)


# Paths of test files and changelogs (Postgres regex, case-insensitive), weighted in hybrid_search.
TEST_FILE_PATTERN = r"(^|/)(tests?|__tests__|specs?)/|\.(test|spec)\.[a-z0-9]+$|(^|/)test_[^/]*\.py$|_test\.(py|go)$"
CHANGELOG_PATTERN = r"(^|/)(history|changelog|changes|news|releases?)(\.[a-z0-9]+)?$"
_TEST_FILE = re.compile(TEST_FILE_PATTERN, re.I)
_CHANGELOG = re.compile(CHANGELOG_PATTERN, re.I)


def file_weight(path: str, test_weight: float, changelog_weight: float) -> float:
    """The same weighting as in _HYBRID_SQL, for code that re-orders results in Python (the reranker)."""
    if _TEST_FILE.search(path):
        return test_weight
    if _CHANGELOG.search(path):
        return changelog_weight
    return 1.0


def hybrid_search(
    collection_name: str,
    query: str,
    ts_query: str | None,
    k: int,
    test_weight: float = 1.0,
    changelog_weight: float = 1.0,
) -> list[Document]:
    """
    Keyword (full-text, ts_rank) + vector (cosine) search fused with RRF — one SQL round trip.
    ts_query is a to_tsquery() expression built by retriever.keyword_query.
    Falls back to plain vector search when there are no keywords, the full-text column isn't
    set up yet, or the hybrid query fails for any reason — a question is never lost to this.
    Each Document gets metadata["retrieval"] = {score, vector_rank, keyword_rank} for debugging/eval.
    test_weight / changelog_weight multiply the fused score of test files / changelogs (1 = no change).
    """
    if not ts_query or not ensure_hybrid_search_schema():
        return similarity_search(collection_name, query, k)

    params = {
        "name": collection_name,
        "vec": _query_vector(query),
        "tsq": ts_query,
        "k": k,
        "pool": max(settings.hybrid_candidates, k),
        "rrf_k": settings.rrf_k,
        "overview": OVERVIEW_SOURCE,
        "test_re": TEST_FILE_PATTERN,
        "test_w": test_weight,
        "log_re": CHANGELOG_PATTERN,
        "log_w": changelog_weight,
    }
    try:
        with _engine.connect() as conn:
            rows = conn.execute(_HYBRID_SQL, params).all()
    except Exception:
        logger.exception("Hybrid search failed — falling back to vector search for this question.")
        return similarity_search(collection_name, query, k)

    docs = _to_documents(rows)
    for doc, r in zip(docs, rows):
        doc.metadata["retrieval"] = {
            "score": float(r[2]),
            "vector_rank": r[3],
            "keyword_rank": r[4],
            "vector_distance": float(r[5]) if r[5] is not None else None,
        }
    return docs


def chunk_metadata(chunk: Chunk) -> dict:
    """JSONB metadata saved with each chunk. Line numbers only exist for real file chunks."""
    meta = {"source": chunk.source_path, "chunk_index": chunk.chunk_index}
    if chunk.start_line is not None and chunk.end_line is not None:
        meta["start_line"] = chunk.start_line
        meta["end_line"] = chunk.end_line
    if chunk.file_hash:
        meta["file_hash"] = chunk.file_hash
    if chunk.scope:
        meta["scope"] = chunk.scope
    if chunk.symbols:
        meta["symbols"] = chunk.symbols
    return meta


def add_chunks_to_store(
    chunks: list[Chunk], collection_name: str, on_progress=None, metadata: dict | None = None
) -> None:
    """
    Embeds and stores chunks in small batches.
    Small batches keep peak RAM low on the free tier, and on_progress(done_count)
    lets the indexing job report live progress to the frontend.
    """
    if not chunks:
        logger.warning("No chunks to add — skipping.")
        return

    store = get_vectorstore(collection_name, metadata)
    batch = settings.embed_batch_size
    # On a brand-new database the embeddings table was only just created by get_vectorstore,
    # so the startup migration couldn't add the full-text column yet.
    ensure_hybrid_search_schema()

    log_truncation(chunks)
    logger.info(f"Adding {len(chunks)} chunks to collection '{collection_name}'")
    for i in range(0, len(chunks), batch):
        part = chunks[i : i + batch]
        store.add_documents([Document(page_content=c.text, metadata=chunk_metadata(c)) for c in part])
        if on_progress:
            on_progress(i + len(part))
    logger.info("Done adding documents.")


def delete_collection(collection_name: str) -> None:
    """
    Removes a collection and all its vectors (embeddings are deleted by ON DELETE CASCADE).
    """
    _forget(collection_name)
    try:
        with _engine.begin() as conn:
            conn.execute(
                text("DELETE FROM langchain_pg_collection WHERE name = :name"),
                {"name": collection_name},
            )
    except Exception:
        logger.debug(f"Nothing to delete for '{collection_name}'")


def rename_collection(old: str, new: str) -> None:
    """
    Atomically swaps a finished temp collection into its real name
    (and replaces an older copy if one exists — used for re-indexing).
    """
    with _engine.begin() as conn:
        conn.execute(
            text("DELETE FROM langchain_pg_collection WHERE name = :new"), {"new": new}
        )
        conn.execute(
            text("UPDATE langchain_pg_collection SET name = :new WHERE name = :old"),
            {"new": new, "old": old},
        )
    _forget(old, new)


def collection_exists(collection_name: str) -> bool:
    """
    Checks whether a collection already has data in it.
    Uses a plain SQL query so that checking never creates an empty collection
    as a side effect (constructing PGVector would).
    """
    query = text("""
        SELECT EXISTS (
            SELECT 1
            FROM langchain_pg_embedding e
            JOIN langchain_pg_collection c ON c.uuid = e.collection_id
            WHERE c.name = :name
        )
        """)
    try:
        with _engine.connect() as conn:
            return bool(conn.execute(query, {"name": collection_name}).scalar())
    except Exception:
        # Tables don't exist yet (fresh database) → nothing has been indexed.
        return False

def log_truncation(chunks: list[Chunk]) -> int:
    """
    Logs how many chunks are longer than the embedding model reads (their tail is never embedded,
    so search can't find what's written there). Returns that count. Diagnostic only — never raises.
    """
    try:
        model = get_embedding_model()
        over, limit = model.count_over_limit([c.text for c in chunks])
    except Exception:  # noqa: BLE001
        return 0
    if limit is not None:
        level = logger.warning if chunks and over / len(chunks) > 0.05 else logger.info
        level(f"Embedding window: {over} of {len(chunks)} chunks exceed {limit} tokens (their tail is not embedded)")
    return over


def ensure_tmp_collection(collection_name: str, metadata: dict) -> None:
    """Creates an empty collection with this metadata (building the PGVector creates it)."""
    get_vectorstore(collection_name, metadata)


@dataclass
class IndexInfo:
    """What an existing index of a repo was built with, and which files (by content hash) it holds."""

    embedding_model: str
    chunker_version: int
    commit_sha: str | None
    ref: str | None
    files: dict[str, str | None] = field(default_factory=dict)  # path → file hash (None = unknown)
    chunk_counts: dict[str, int] = field(default_factory=dict)  # path → number of chunks

    @property
    def reusable(self) -> bool:
        """Chunks can be copied into a new index only if the same model and chunker made them."""
        return (
            is_current_model(self.embedding_model)
            and self.chunker_version == CHUNKER_VERSION
            and all(h for h in self.files.values())
        )


def index_info(collection_name: str) -> IndexInfo | None:
    """None when the repo isn't indexed (or the tables don't exist yet)."""
    try:
        with _engine.connect() as conn:
            coll = conn.execute(
                text("SELECT uuid, cmetadata FROM langchain_pg_collection WHERE name = :name"),
                {"name": collection_name},
            ).first()
            if coll is None:
                return None
            rows = conn.execute(
                text(
                    """
                    SELECT e.cmetadata->>'source', e.cmetadata->>'file_hash', count(*)
                    FROM langchain_pg_embedding e
                    WHERE e.collection_id = :uuid AND e.cmetadata->>'source' IS DISTINCT FROM :overview
                    GROUP BY 1, 2
                    """
                ),
                {"uuid": coll[0], "overview": OVERVIEW_SOURCE},
            ).all()
    except Exception:  # noqa: BLE001 — fresh database: nothing indexed
        logger.debug("index_info: tables not ready", exc_info=True)
        return None
    meta = coll[1] or {}
    info = IndexInfo(
        embedding_model=meta.get("embedding_model") or LEGACY_EMBEDDING_MODEL,
        chunker_version=int(meta.get("chunker_version") or 1),
        commit_sha=meta.get("commit_sha"),
        ref=meta.get("ref"),
    )
    for path, digest, count in rows:
        if path in info.files and info.files[path] != digest:
            info.files[path] = None  # two hashes for one file → don't trust it
        else:
            info.files[path] = digest
        info.chunk_counts[path] = info.chunk_counts.get(path, 0) + int(count)
    return info


def copy_chunks(src: str, dst: str, paths: list[str]) -> int:
    """
    Copies the chunks (text, metadata AND embedding) of these files from collection src to dst,
    so unchanged files are never embedded again. Returns how many chunks were copied.
    """
    if not paths:
        return 0
    with _engine.begin() as conn:
        result = conn.execute(
            text(
                """
                INSERT INTO langchain_pg_embedding (id, collection_id, embedding, document, cmetadata)
                SELECT gen_random_uuid()::text,
                       (SELECT uuid FROM langchain_pg_collection WHERE name = :dst),
                       e.embedding, e.document, e.cmetadata
                FROM langchain_pg_embedding e
                JOIN langchain_pg_collection c ON c.uuid = e.collection_id
                WHERE c.name = :src AND e.cmetadata->>'source' = ANY(:paths)
                """
            ),
            {"src": src, "dst": dst, "paths": list(paths)},
        )
        return result.rowcount or 0


def check_embedding_dimension() -> None:
    """
    The vector column has a fixed size. If EMBEDDING_MODEL_NAME was changed to a model with another
    size, inserts and searches would fail on every request — refuse to start with a clear message instead.
    """
    with _engine.connect() as conn:
        dims = conn.execute(
            text(
                """
                SELECT atttypmod FROM pg_attribute
                WHERE attrelid = to_regclass('langchain_pg_embedding') AND attname = 'embedding' AND NOT attisdropped
                """
            )
        ).scalar()
    if dims and dims > 0 and dims != EMBEDDING_DIM:
        raise RuntimeError(
            f"The database stores {dims}-dimension vectors, but {settings.embedding_model_name} makes "
            f"{EMBEDDING_DIM}-dimension ones. Pick a {dims}-dimension model, or use a fresh database."
        )
