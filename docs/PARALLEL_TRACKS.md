# Parallel build: shared rules for tracks T1–T5

Phases 2–8 are built by five tracks in separate git worktrees and merged afterwards. Read
`CLAUDE.md`, the spec (`ainsurtech_ai_proposal_platform_architecture.md`), `docs/adr/` and this
file before writing code.

## Already built (foundation): reuse, never copy
| Need | Use |
|---|---|
| Long work | `services/jobs.create_job(...)` in the request transaction, return `202 JobAccepted` (`schemas/jobs.py`) |
| Task code | `workers/base.job_task(name, queue=...)`; raise `PermanentJobError(code, msg)` / `TransientJobError(code)`; `ctx.progress(pct, stage)` |
| Task modules | put them in `app/workers/tasks_<track>.py` (auto-discovered) |
| Routers | any `app/api/v1/<name>.py` with `router` is auto-included |
| Models | any `app/models/<name>.py` is auto-imported |
| Idempotency-Key | `services/idempotency.run_idempotent` (action must not commit) |
| Files | `providers/storage.get_storage()`, `Keys.*`, `safe_filename` |
| AI | `providers/ai.get_ai_provider()`; register deterministic fakes with `@register_fake("<task>")` next to the code that calls `generate` |
| Cross-track shapes | `domain/contracts.py` (do not change a contract; ask in your report if one is wrong) |
| Pagination, errors, auth, audit | `repositories/pagination.apply_keyset`, `core/errors.py`, `api/deps.require`, `services/audit.record` |
| Proposal states | `services/proposal_state.transition`, `on_new_revision` |
| Frontend jobs and uploads | `hooks/useJobProgress.ts`, `api/upload.ts`, `api/client.apiRequest` |

## Isolation (each track uses its own resources; N = track number 1–5)
- Copy the main checkout's `.env` into your worktree root (never commit it).
- Install: `cd backend && uv sync`; `cd frontend && pnpm install --frozen-lockfile`.
- Dev database `proposal_ai_t<N>`, test database `proposal_ai_test_t<N>`, migration-check
  database `proposal_ai_migration_check_t<N>`, Redis DB index `N+2` (broker and results),
  Milvus collection `proposal_chunks_t<N>`, API port `2800<N>`, Vite port `5180+N`.
- Export for every command:
  ```bash
  export DATABASE_URL=postgresql+asyncpg://<user>:<pw>@localhost:15432/proposal_ai_t<N>  # user/pw from .env
  export TEST_DATABASE_NAME=proposal_ai_test_t<N> MIGRATION_CHECK_DB=proposal_ai_migration_check_t<N>
  export REDIS_URL=redis://localhost:16379/<N+2> CELERY_RESULT_BACKEND=redis://localhost:16379/<N+2>
  export MILVUS_COLLECTION=proposal_chunks_t<N>
  ```
  Create the dev database with `psql`/asyncpg, then `uv run alembic upgrade head` and `make seed`.
- Run your own API (`uv run uvicorn --factory app.main:create_app --port 2800<N>`), outbox relay
  (`uv run python -m app.workers.outbox_relay`) and Celery worker
  (`uv run celery -A app.workers.celery_app worker -Q <queues> --pool=solo`) from the worktree.
  Kill them when done.
- Frontend: `API_PROXY_TARGET=http://localhost:2800<N> pnpm exec vite --port 518<N>`; Playwright with
  `E2E_BASE_URL=http://localhost:518<N>`; types with
  `pnpm exec openapi-typescript http://localhost:2800<N>/api/openapi.json -o src/api/schema.d.ts`.
- Never: stop, rebuild or reconfigure the shared Compose stack; flush Redis; touch another track's
  databases, Redis DB or collection; push; edit files owned by another track.

## Merge rules
- Migration: exactly one file, `alembic/versions/000<N+2>_<name>.py`, `revision = "000<N+2>"`,
  `down_revision = "0002"`. The merge re-chains them in track order. Never edit 0001/0002.
- Shared files you may append to (keep edits small, inside your own block): `core/config.py`
  (your marked section), `.env.example` (your own section at the end), `frontend/src/styles.css`
  (append a block headed by a comment with your track), `pyproject.toml` (only if a dependency is
  truly missing; say so in the report), `frontend/src/app/App.tsx` only to add routes for pages
  that have no placeholder yet.
- Replace your placeholder pages; do not edit other tracks' placeholders.
- Commit in your worktree branch with clear messages (end with the Co-Authored-By trailer used in
  this repo). Do not merge into main.

## Done for a track (report each item honestly)
`ruff format --check`, `ruff check`, `mypy app`, your pytest suites (unit + integration + security)
green; `make migration-check` with your env; your API driven over HTTP including failure probes;
your UI driven with Playwright (add `frontend/e2e/<track>.spec.ts`); `pnpm typecheck`, eslint and
vitest green. Update `docs/IMPLEMENTATION_PLAN.md` only in your phase rows. Final report: what was
built, files, endpoints, test counts, probes run, anything not done or not verified, and any
contract or shared-file change the merge must know about.
