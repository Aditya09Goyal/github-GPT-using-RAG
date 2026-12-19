"""
Default model names, kept in a module with no other imports so the Dockerfile can read them
(scripts/download_models.py) without loading the app settings, which need real secrets.
"""

# Embedding model. snowflake-arctic-embed-xs: same size / RAM as all-MiniLM-L6-v2 (6 layers, 384 dims),
# but reads 512 tokens instead of 256 and scores much higher on retrieval benchmarks.
# Code-trained models (jina-embeddings-v2-base-code, 0.64 GB) don't fit a 512 MB server.
EMBEDDING_MODEL = "snowflake/snowflake-arctic-embed-xs"

# What repos indexed before the model was recorded were embedded with.
LEGACY_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"

# Cross-encoder that re-orders the fused (keyword + vector) results. ~80 MB, runs on ONNX like the embedder.
RERANKER_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
