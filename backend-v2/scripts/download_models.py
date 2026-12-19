"""
Downloads the embedding model and the reranker into the image at build time, so startup is fast.
Reads the default names from app/core/model_defaults.py (no settings / secrets needed); set
EMBEDDING_MODEL_NAME / RERANKER_MODEL at build time to bake in others.
    python scripts/download_models.py /app/.cache/fastembed
"""

import importlib.util
import os
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "model_defaults", Path(__file__).resolve().parent.parent / "app" / "core" / "model_defaults.py"
)
defaults = importlib.util.module_from_spec(spec)
spec.loader.exec_module(defaults)

cache_dir = sys.argv[1] if len(sys.argv) > 1 else None
embedding = os.environ.get("EMBEDDING_MODEL_NAME") or defaults.EMBEDDING_MODEL
reranker = os.environ.get("RERANKER_MODEL", defaults.RERANKER_MODEL)

from fastembed import TextEmbedding  # noqa: E402

TextEmbedding(embedding, cache_dir=cache_dir)
print(f"downloaded embedding model {embedding}")

if reranker:
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    TextCrossEncoder(reranker, cache_dir=cache_dir)
    print(f"downloaded reranker {reranker}")
