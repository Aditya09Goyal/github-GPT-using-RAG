import re
from typing import Literal

from langchain_core.documents import Document

from app.core.config import settings
from app.core.logging import get_logger
from app.services import reranker
from app.services.vectorstore import file_weight, get_overview_doc, hybrid_search, similarity_search

logger = get_logger(__name__)

SearchMode = Literal["hybrid", "vector"]

# Question words and generic "talking about code" words. They'd match nearly every chunk
# (every chunk starts with "File: ..."), so they only add noise to the keyword ranking.
# Only applied to single words — parts of an identifier (get_user → get, user) are always kept.
STOP_WORDS = frozenset(
    """
    a about above after all also am an and any are as at be been being but by can could did do does doing
    done for from had has have having he her here him his how i if in into is it its just me more most my
    no not of on or our out over please same she should so some such than that the their them then there
    these they this those through to too under up us very was we were what when where which while who whom
    why will with would you your yours
    explain explains describe show shows tell give list find get gets work works working happen happens
    happening use used uses using defined define defines definition implement implemented implementation
    code file files function functions method methods class classes repo repository project codebase app
    application thing things part parts way does mean means purpose
    """.split()
)

MAX_TERMS = 16
_TERM = re.compile(r"[A-Za-z0-9_]+(?:[./\\:-]+[A-Za-z0-9_]+)*")
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]+")
# same two rules as the tsvector column in vectorstore.py
_CAMEL_1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_2 = re.compile(r"([A-Z])([A-Z][a-z])")


def _camel_split(word: str) -> list[str]:
    return _CAMEL_2.sub(r"\1 \2", _CAMEL_1.sub(r"\1 \2", word)).split()


def keyword_query(question: str) -> str | None:
    """
    Turns a question into a to_tsquery() expression, mirroring how the full-text column is built:
      "Where is useAuth defined?"   → (useauth | use <-> auth)
      "what is MAX_FILE_BYTES"      → max <-> file <-> bytes
      "explain app/core/auth.py"    → app <-> core <-> auth <-> py
      "which PORT does it run on"   → port | run
    Terms are OR-ed: ts_rank then favours chunks that contain more (and rarer-in-chunk) terms.
    Output only ever contains [a-z0-9], spaces, parentheses, "|" and "<->", so it is always valid
    tsquery syntax. Returns None when nothing useful is left (→ vector search only).
    """
    terms: list[str] = []
    seen: set[str] = set()

    for raw in _TERM.findall(question):
        pieces = [p for p in _NON_ALNUM.split(raw) if p]  # snake_case, dotted, paths → pieces
        words = [w.lower() for p in pieces for w in _camel_split(p)]
        pieces = [p.lower() for p in pieces]

        if len(words) == 1:
            w = words[0]
            if len(w) < 2 or w in STOP_WORDS:
                continue
            term = w
        else:
            if all(len(w) == 1 for w in words):  # "e.g", "a/b"
                continue
            # the identifier as written (useAuth → useauth) OR as a phrase of its parts
            # (use <-> auth, which also matches use_auth / UseAuth / "use auth")
            options = list(dict.fromkeys([" <-> ".join(pieces), " <-> ".join(words)]))
            term = options[0] if len(options) == 1 else "(" + " | ".join(options) + ")"

        if term not in seen:
            seen.add(term)
            terms.append(term)
        if len(terms) >= MAX_TERMS:
            break

    return " | ".join(terms) or None


def is_relevant(doc: Document, max_distance: float | None = None) -> bool:
    """
    Keeps a chunk if it matched a keyword of the question, OR its meaning is close enough
    (cosine distance <= max_vector_distance). Chunks with no retrieval info are always kept.
    """
    r = doc.metadata.get("retrieval")
    if not r:
        return True  # plain vector mode: no info to judge with
    if r.get("keyword_rank") is not None:
        return True  # the question's words appear in this chunk
    dist = r.get("vector_distance")
    limit = settings.max_vector_distance if max_distance is None else max_distance
    return dist is None or dist <= limit


# Questions that are ABOUT tests or changes keep those files at full weight.
# (?<![a-z]) / (?![a-z]) instead of \b, so "test_cli_runner" and "unit-test" count too.
_ASKS_ABOUT_TESTS = re.compile(
    r"(?<![a-z])(tests?|testing|tested|specs?|unit|pytest|jest|mocha|vitest|fixtures?|coverage)(?![a-z])", re.I
)
_ASKS_ABOUT_CHANGES = re.compile(
    r"(?<![a-z])(changelog|history|changed|changes|releases?|released|versions?|breaking|deprecat\w*|migrat\w*|upgrad\w*)(?![a-z])",
    re.I,
)


def file_weights(question: str) -> tuple[float, float]:
    """(test file weight, changelog weight) for this question — see config.test_file_weight."""
    tests = 1.0 if _ASKS_ABOUT_TESTS.search(question) else settings.test_file_weight
    changes = 1.0 if _ASKS_ABOUT_CHANGES.search(question) else settings.changelog_weight
    return tests, changes


def retrieve_relevant_chunks(
    query: str,
    collection_name: str,
    top_k: int | None = None,
    mode: SearchMode | None = None,
    rerank: bool | None = None,
) -> list[Document]:
    """
    Finds the chunks most relevant to the query in a repo's collection.
      mode="hybrid" (default): keyword + vector search merged with Reciprocal Rank Fusion
      mode="vector": cosine similarity only
    With the reranker on, rerank_candidates results are fetched and re-scored by the cross-encoder,
    and the best top_k are returned.
    Returns the raw Documents (text + metadata) — formatting them into a
    prompt is rag_chain.py's job, not this one.
    """
    k = top_k or settings.retriever_top_k
    mode = mode or settings.search_mode
    # rerank=None → whatever is configured; False turns it off; True can't turn on a model that isn't there
    use_reranker = reranker.enabled() and rerank is not False
    fetch = max(k, settings.rerank_candidates) if use_reranker else k

    if mode == "hybrid":
        ts_query = keyword_query(query)
        test_w, log_w = file_weights(query)
        results = hybrid_search(collection_name, query, ts_query, fetch, test_weight=test_w, changelog_weight=log_w)
        kept = [d for d in results if is_relevant(d)]
        if len(kept) < len(results):
            logger.info(f"Relevance filter dropped {len(results) - len(kept)} of {len(results)} chunks (off-topic)")
        results = kept
    else:
        ts_query = None
        test_w, log_w = 1.0, 1.0  # plain vector mode: unweighted, as before
        results = similarity_search(collection_name, query, fetch)

    if use_reranker:
        results = reranker.rerank(query, results, k, weight=lambda path: file_weight(path, test_w, log_w))
    else:
        results = results[:k]

    logger.info(
        f"Retrieved {len(results)} chunks ({mode}{', reranked' if use_reranker else ''}) for query: "
        f"'{query}' (collection: {collection_name})" + (f" · keywords: {ts_query}" if ts_query else "")
    )
    for doc in results:
        m = doc.metadata
        logger.info(
            f"  - {m.get('source')} L{m.get('start_line')}-{m.get('end_line')} "
            f"(chunk {m.get('chunk_index')}) {m.get('retrieval', '')}"
        )

    return results


def get_overview(collection_name: str) -> Document | None:
    """
    Fetches the repo overview chunk (description, contributors, file list, README start).
    Plain SQL + in-memory cache. Repos indexed before the overview existed return None.
    """
    try:
        return get_overview_doc(collection_name)
    except Exception:
        logger.exception("Could not load the repo overview")
        return None