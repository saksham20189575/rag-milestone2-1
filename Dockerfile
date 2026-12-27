# Mutual Fund FAQ Assistant — production image for Render (and local Docker).
# Serves FastAPI + FundFacts UI with shipped corpus under data/index.
# Daily Groww ingest stays on GitHub Actions; this image is query-only.

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    HF_HOME=/app/.cache/huggingface \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # Run from the source tree so src/web static assets resolve correctly.
    PYTHONPATH=/app

# System libs commonly needed by PyTorch / scientific wheels on slim images.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libgomp1 \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Dependency layer (cached until lockfile changes).
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Application code + curated corpus (indexes are read-only at runtime).
COPY src ./src
COPY data/sources.yaml ./data/sources.yaml
COPY data/processed ./data/processed
COPY data/chunks ./data/chunks
COPY data/index ./data/index

# Ensure the project env is complete after sources land.
RUN uv sync --frozen --no-dev --no-install-project

# Bake BGE-small into the image so first chat does not download on cold start.
# Override EMBEDDING_MODEL at runtime only if the image was rebuilt for that model.
ARG EMBEDDING_MODEL=BAAI/bge-small-en-v1.5
ENV EMBEDDING_PROVIDER=bge \
    EMBEDDING_MODEL=${EMBEDDING_MODEL}
RUN uv run python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('${EMBEDDING_MODEL}')"

ENV PATH="/app/.venv/bin:$PATH"

# Render injects PORT; default 8000 for local `docker run`.
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn src.api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
