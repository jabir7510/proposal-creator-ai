COMPOSE = docker compose

.PHONY: reindex e2e seed env up down logs migrate migration-check test test-integration lint format typecheck worker reset-demo smoke eval create-admin

env:
	python3 scripts/init_env.py

up: env
	$(COMPOSE) up -d --build --wait --remove-orphans

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f --tail=100

migrate: env
	cd backend && uv run alembic upgrade head

migration-check: env
	cd backend && PYTHONPATH=. uv run python ../scripts/migration_check.py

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

create-admin: export CREATE_ADMIN_PASSWORD = $(PASSWORD)
create-admin: env ## make create-admin EMAIL=you@example.com NAME="Your Name" PASSWORD='12+ chars' (omit PASSWORD to be asked)
	@test -n "$(EMAIL)" || (echo "Usage: make create-admin EMAIL=you@example.com NAME=\"Your Name\" PASSWORD='12+ chars'" && exit 1)
	@cd backend && ADMIN_PASSWORD="$$CREATE_ADMIN_PASSWORD" PYTHONPATH=. uv run python ../scripts/create_admin.py --email "$(EMAIL)" --name "$(or $(NAME),Administrator)"

reindex: env ## queue re-indexing of all knowledge sources (after an embedding model change)
	cd backend && PYTHONPATH=. uv run python ../scripts/reindex.py

smoke: env ## drive the whole demo over HTTP against the running stack (after make seed)
	cd backend && PYTHONPATH=. uv run python ../scripts/smoke_demo.py

eval: env ## RAG and analysis evaluation with the configured AI provider (uses API quota)
	cd backend && PYTHONPATH=. uv run python ../scripts/evaluate_rag.py

reset-demo: env ## delete ALL data of the demo workspace (local/test only), then `make seed`
	cd backend && PYTHONPATH=. uv run python ../scripts/reset_demo_data.py --workspace-slug ainsurtech-demo --yes

e2e: ## browser tests against the running stack (make up && make seed first)
	cd frontend && PLAYWRIGHT_BROWSERS_PATH=$${PLAYWRIGHT_BROWSERS_PATH:-/data/cache/ms-playwright} pnpm e2e
