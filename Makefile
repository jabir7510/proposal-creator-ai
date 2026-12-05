COMPOSE = docker compose

.PHONY: seed env up down logs migrate migration-check test test-integration lint format typecheck worker

env:
	python3 scripts/init_env.py

up: env
	$(COMPOSE) up -d --build --wait

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f --tail=100

migrate: env
	cd backend && uv run alembic upgrade head

migration-check: env
	cd backend && uv run alembic upgrade head && uv run alembic downgrade base && uv run alembic upgrade head && uv run alembic check

test:
	cd backend && uv run pytest -q tests/unit
	cd frontend && pnpm test

test-integration: env
	cd backend && uv run pytest -q tests/integration tests/security

lint:
	cd backend && uv run ruff check . && uv run ruff format --check .
	cd frontend && pnpm lint

format:
	cd backend && uv run ruff format . && uv run ruff check --fix .
	cd frontend && pnpm format

typecheck:
	cd backend && uv run mypy
	cd frontend && pnpm typecheck

worker: env
	cd backend && uv run celery -A app.workers.celery_app worker -Q crawl,ingestion,analysis,documents,email -c 1

seed: env
	cd backend && PYTHONPATH=. uv run python ../scripts/seed_demo.py
