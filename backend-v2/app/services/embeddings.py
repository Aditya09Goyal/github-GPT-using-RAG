import threading

from fastembed import TextEmbedding
from langchain_core.embeddings import Embeddings

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Retrieval models trained with an instruction in front of the QUESTION (documents get none).
_QUERY_PREFIXES = {
    "snowflake/snowflake-arctic-embed": "Represent this sentence for searching relevant passages: ",
    "baai/bge-": "Represent this sentence for searching relevant passages: ",
}


def query_prefix(model_name: str) -> str:
    if settings.embedding_query_prefix is not None:
        return settings.embedding_query_prefix
    name = model_name.lower()
    return next((p for key, p in _QUERY_PREFIXES.items() if name.startswith(key)), "")


def model_info(model_name: str) -> dict:
    """fastembed's description of a model (dim, size, ...). Raises ValueError for unknown models."""
    for m in TextEmbedding.list_supported_models():
        if m["model"].lower() == model_name.lower():
            return m
    raise ValueError(f"Unknown embedding model '{model_name}' — pick one from fastembed's supported list")


def embedding_dim(model_name: str | None = None) -> int:
    return int(model_info(model_name or settings.embedding_model_name)["dim"])


class FastEmbedEmbeddings(Embeddings):
    """
    LangChain-compatible wrapper around fastembed.
    fastembed runs the model on ONNX Runtime instead of PyTorch, so it needs a fraction
    of the RAM (fits Render's 512 MB free tier). Vectors come out normalized (unit length).
    """

    def __init__(self, model_name: str, cache_dir: str | None = None):
        # threads=1 keeps ONNX Runtime's memory use low
        self.model_name = model_name
        self.model = TextEmbedding(model_name=model_name, cache_dir=cache_dir, threads=1)
        self.prefix = query_prefix(model_name)
        self._counter = None
        self._counter_lock = threading.Lock()

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        # small batches = lower peak RAM while indexing big repos
        return [v.tolist() for v in self.model.embed(texts, batch_size=8)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self.model.query_embed(self.prefix + text))).tolist()

    def max_tokens(self) -> int | None:
        try:
            return int(self.model.model.tokenizer.truncation["max_length"])
        except Exception:  # noqa: BLE001 — internal attribute; the check is only diagnostic
            return None

    def count_over_limit(self, texts: list[str]) -> tuple[int, int | None]:
        """
        How many texts are longer than the model reads (their tail is silently cut off and never
        embedded). Uses a copy of the model's tokenizer with truncation switched off.
        Returns (count, limit); (0, None) if the tokenizer isn't reachable.
        """
        limit = self.max_tokens()
        if limit is None:
            return 0, None
        with self._counter_lock:
            if self._counter is None:
                from tokenizers import Tokenizer

                tok = Tokenizer.from_str(self.model.model.tokenizer.to_str())
                tok.no_truncation()
                tok.no_padding()
                self._counter = tok
            counter = self._counter
        # small batches: encodings of a whole big repo at once would take hundreds of MB
        over = 0
        for i in range(0, len(texts), 128):
            over += sum(1 for e in counter.encode_batch(texts[i : i + 128]) if len(e.ids) > limit)
        return over, limit


# Cached at module level — loading the model is slow, so do it once per app run.
_embedding_model: FastEmbedEmbeddings | None = None
_model_lock = threading.Lock()


def get_embedding_model() -> FastEmbedEmbeddings:
    """
    Returns a singleton embedding model.
    First call loads (and, the very first time, downloads) the model; later calls reuse it.
    """
    global _embedding_model

    if _embedding_model is None:
        with _model_lock:
            if _embedding_model is None:
                logger.info(f"Loading embedding model: {settings.embedding_model_name}")
                _embedding_model = FastEmbedEmbeddings(
                    model_name=settings.embedding_model_name,
                    cache_dir=settings.embedding_cache_dir,
                )
                logger.info("Embedding model loaded.")

    return _embedding_model
