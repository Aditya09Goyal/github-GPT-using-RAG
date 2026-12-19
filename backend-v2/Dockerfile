FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    HF_HUB_DISABLE_SYMLINKS_WARNING=1

# git is needed to clone repos
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 1) install dependencies (cached unless pyproject.toml changes)
COPY pyproject.toml .
RUN pip install --no-cache-dir uv && uv pip install --system --no-cache -r pyproject.toml

# 2) download the embedding model + reranker at build time, so startup is fast
#    (only these two small files are copied first, so code changes don't re-download the models)
COPY app/core/model_defaults.py app/core/model_defaults.py
COPY scripts/download_models.py scripts/download_models.py
RUN python scripts/download_models.py /app/.cache/fastembed

# 3) copy the app code
COPY app ./app

# Render gives the port in $PORT. --proxy-headers: the client IP comes from X-Forwarded-For
# (Render's / Vercel's proxy), so per-IP rate limits see real clients.
# To run the indexing worker as its own service instead, use the command:  python -m app.worker
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
