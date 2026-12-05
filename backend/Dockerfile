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
COPY assets /srv/assets
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
COPY backend/app ./app
USER app
EXPOSE 8000
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000"]
