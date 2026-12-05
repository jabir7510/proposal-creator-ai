# API and worker image. Build from the repository root (assets/ is needed at runtime):
#   docker build -f backend/Dockerfile -t proposal-ai-backend:local .
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS deps
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev

FROM python:3.12-slim-bookworm
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd --system --uid 10001 --create-home app
# Same relative layout as the repository: backend/app and assets/ are siblings.
WORKDIR /srv/backend
COPY --from=deps /opt/venv /opt/venv
# The local embedding model is fetched at build time, so containers need no network for it.
ARG LOCAL_EMBEDDING_MODEL=nomic-ai/nomic-embed-text-v1.5-Q
RUN HF_HUB_DISABLE_XET=1 python -c "import sys; from fastembed import TextEmbedding; \
    TextEmbedding(sys.argv[1], cache_dir='/srv/models')" "$LOCAL_EMBEDDING_MODEL" \
    && chmod -R a+rX /srv/models && rm -rf /root/.cache /tmp/*
ENV EMBEDDING_CACHE_DIR=/srv/models HF_HUB_OFFLINE=1
COPY assets /srv/assets
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
COPY backend/app ./app
USER app
EXPOSE 8000
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000"]
