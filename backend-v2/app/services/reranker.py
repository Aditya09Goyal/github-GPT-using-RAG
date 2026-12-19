"""
Cross-encoder re-ranking.

RRF only merges two rankings that each looked at the question OR the chunk separately (vector search
compares two independent embeddings; keyword search counts words). A cross-encoder reads the question
and the chunk TOGETHER and scores how well the chunk answers it — much better ordering, but too slow for
the whole repo. So: hybrid search fetches ~20 candidates cheaply, the cross-encoder re-scores just those,
and the best top_k go to the LLM.

The model (~80 MB on disk, ~100 MB RAM at run time, ONNX via fastembed) is loaded on first use. It is
off by default when indexing runs in the same process (see settings.reranker_enabled — both together
don't fit in 512 MB). If it can't be loaded, search simply keeps the RRF order.
"""

import math
import threading
from collections.abc import Callable

from langchain_core.documents import Document

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_model = None
_failed = False
_lock = threading.Lock()


def enabled() -> bool:
    if not settings.reranker_model or _failed:
        return False
    if settings.reranker_enabled is not None:
        return settings.reranker_enabled
    return not settings.run_indexer_in_api  # auto: only when indexing doesn't share this process's RAM


def get_reranker():
    """The cross-encoder, loaded once. None when disabled or it failed to load."""
    global _model, _failed
    if not enabled():
        return None
    if _model is None:
        with _lock:
            if _model is None and not _failed:
                try:
                    from fastembed.rerank.cross_encoder import TextCrossEncoder

                    logger.info(f"Loading reranker: {settings.reranker_model}")
                    _model = TextCrossEncoder(
                        model_name=settings.reranker_model, cache_dir=settings.embedding_cache_dir, threads=1
                    )
                except Exception:
                    _failed = True
                    logger.exception("Could not load the reranker — search keeps the fused (RRF) order")
                    return None
    return _model


def rerank(
    query: str, docs: list[Document], top_k: int, weight: Callable[[str], float] | None = None
) -> list[Document]:
    """
    The top_k docs, best first, by cross-encoder score (kept in metadata["retrieval"]["rerank_score"]).
    weight(path), if given, scales each doc's relevance: the score is turned into a 0-1 probability
    (sigmoid) and multiplied by it — the same test-file / changelog weighting as the hybrid search.
    Falls back to the incoming order if the reranker is off or fails.
    """
    if len(docs) <= 1:
        return docs[:top_k]
    model = get_reranker()
    if model is None:
        return docs[:top_k]
    try:
        # batch_size=2: ONNX Runtime's working memory grows with the batch (measured: 8 → +60 MB peak)
        scores = list(model.rerank(query, [d.page_content for d in docs], batch_size=2))
    except Exception:
        logger.exception("Reranking failed — keeping the fused order for this question")
        return docs[:top_k]
    def final(i: int) -> float:
        if weight is None:
            return scores[i]
        return weight(docs[i].metadata.get("source", "")) / (1.0 + math.exp(-scores[i]))

    order = sorted(range(len(docs)), key=final, reverse=True)
    out = []
    for i in order[:top_k]:
        d = docs[i]
        info = dict(d.metadata.get("retrieval") or {})
        info["rerank_score"] = float(scores[i])
        info["fused_rank"] = i + 1
        d.metadata["retrieval"] = info
        out.append(d)
    return out
