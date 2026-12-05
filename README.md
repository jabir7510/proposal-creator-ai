# AInsurtech Proposal AI (demo)

> Demonstration system, subject to AInsurtech review and approval. AInsurtech has not approved,
> endorsed or deployed it. Use synthetic data only.

Specification: [`ainsurtech_ai_proposal_platform_architecture.md`](ainsurtech_ai_proposal_platform_architecture.md) ·
Plan: [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md) · Decisions: [`docs/adr/`](docs/adr/README.md)

## Stack
React + TypeScript (Vite) frontend; Python FastAPI API and Celery workers; PostgreSQL; Redis;
Garage (S3) for files; Milvus for vectors; embeddings computed locally; Gemini or Groq for text
generation; SMTP (Mailtrap sandbox for testing, Gmail for real delivery) for email.

## Requirements
Docker with Compose, Python 3.12 with `uv`, Node 22 with `pnpm` (only for building the frontend).

## Run
```bash
make up        # creates .env with random local secrets, builds, starts, waits for health checks
```

| Service | URL |
|---|---|
| Web app | http://localhost:5173 |
| API docs | http://localhost:8000/api/docs |

Host ports are shifted (Postgres 15432, Redis 16379, Garage 13900) to avoid clashing with
other local projects. All ports bind to 127.0.0.1 only.

## Demo accounts
`make seed` creates the `ainsurtech-demo` workspace with one user per role (two sales users, so
submitting and approving are done by different people). The password is `DEMO_USER_PASSWORD` in
your local `.env`.

| Role | Email |
|---|---|
| Admin | admin@ainsurtech-demo.example.com |
| Sales | sales@ainsurtech-demo.example.com, sales2@ainsurtech-demo.example.com |
| Approver | approver@ainsurtech-demo.example.com |
| Reviewer | reviewer@ainsurtech-demo.example.com |

Public lead chat: http://localhost:5173/intake

Create your own administrator (all permissions in the workspace):
```bash
make create-admin EMAIL=you@example.com NAME="Your Name" PASSWORD='at-least-12-characters'
```
Leave out `PASSWORD` to be asked at a hidden prompt. Running it again for an existing user makes
them admin and, if `PASSWORD` is given, sets the new password. Users can also reset a forgotten
password from the sign-in page; the link is emailed and expires after 30 minutes.

## Demo
```bash
make seed      # users, rate card, approved public capability records, a fictional lead
make smoke     # drives the whole flow over HTTP: upload -> analysis -> estimate -> PPTX/PDF -> approval -> email (Mailtrap)
make reset-demo && make seed   # start the demo workspace again (deletes only that workspace)
```
Walkthrough: [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md). Limits of this build:
[`docs/KNOWN_LIMITATIONS.md`](docs/KNOWN_LIMITATIONS.md). Analysis uses the live model of the selected provider, so each run spends API quota.

## AI providers
| Job | Runs on | Setting in `.env` |
|---|---|---|
| Embeddings (indexing, search) | This machine, CPU (`fastembed`, built into the backend image) | `LOCAL_EMBEDDING_MODEL` |
| Text generation (analysis, work breakdown) | Gemini or Groq, one at a time | `AI_PROVIDER=gemini` or `groq` |

Set the key of the selected provider (`GEMINI_API_KEY` or `GROQ_API_KEY`), then recreate the API
and workers so they read it: `docker compose up -d --force-recreate api worker-analysis`.
Groq limits tokens per minute, so analyses are sent in small batches and take longer; keep
`GROQ_MAX_REQUEST_TOKENS` within your account's limit (ADR 0017).

After changing the embedding model, or upgrading from Gemini embeddings:
```bash
make up        # rebuilds the image with the model
make reindex   # queues every document, web page and approved capability again
```

The sidebar's currency choice only changes how amounts are displayed (USD, or INR at 95 per USD);
stored values and proposal documents stay in USD (ADR 0018).

## Run the API and web app in your own terminals
The databases, storage and workers stay in Docker; free ports 8000 and 5173 first.
```bash
docker compose stop api frontend
cd backend && uv run uvicorn --factory app.main:create_app --reload --host 127.0.0.1 --port 8000
cd frontend && pnpm dev
```

## Architecture
```
React (Vite) --/api--> FastAPI (api -> services -> repositories/providers; pure domain)
                          | one transaction: change + job + outbox row
                          v
                   PostgreSQL (source of truth) --outbox relay--> Redis --> Celery workers
                          ^                                                 crawl | ingestion |
                          +------------- progress, results ----------------  analysis | documents | email
Garage S3: uploads, extracted JSON, artefacts     Milvus: dense + BM25 hybrid, RRF
SMTP: Mailtrap sandbox / Gmail    Embeddings: local    Text generation: Gemini or Groq
```
| Phase | What it does | Key modules |
|---|---|---|
| 1 | Auth (Argon2id, HS256 JWT, rotating refresh cookie, CSRF), RBAC, leads, chat intake, audit | `core/`, `api/v1/{auth,prospects,chat}` |
| 2-3 | Presigned uploads, signature and archive checks, scanner hook, SSRF-safe crawler, parsers with provenance | `ingestion/`, `providers/crawler.py`, `services/document_pipeline.py` |
| 4-5 | Chunking, embedding cache, Milvus hybrid search with filters built only in the repository, staged analysis with citation validation | `rag/`, `services/analysis_pipeline.py` |
| 6 | WBS drafting, deterministic Decimal estimator, rate cards, working-day scheduling | `domain/estimation.py`, `services/estimation.py` |
| 7 | Proposal JSON, immutable revisions, python-pptx renderer, LibreOffice PDF, previews | `proposals/`, `backend/Dockerfile.documents` |
| 8 | Approval bound to revision, PDF checksum, recipient, subject and body; idempotent SMTP send | `services/{approval,email}.py` |
| 9 | Rate limits, per-lead AI budget, metrics, JSON worker logs, demo reset, smoke test | `observability/`, `scripts/` |

Decisions: [`docs/adr/`](docs/adr/README.md). RAG evaluation: [`docs/rag-evaluation-report.md`](docs/rag-evaluation-report.md).

## Repository
```
backend/app/   api/v1  core  db  domain  ingestion  models  observability  proposals
               providers  rag  repositories  schemas  services  workers
backend/tests/ unit  integration  security
frontend/src/  api  app  components  features/<area>  hooks      frontend/e2e/ (Playwright)
assets/        brand  fonts  catalog  demo  rag_eval
scripts/       seed_demo  seed_estimation  smoke_demo  reset_demo_data  reindex  evaluate_rag  make_demo_files
docs/          adr  DEMO_SCRIPT  KNOWN_LIMITATIONS  IMPLEMENTATION_PLAN  rag-evaluation-report
```

## Configuration
All settings are read in `backend/app/core/config.py`; `.env.example` lists them with safe
defaults. Notable: `AI_PROVIDER` with `GEMINI_API_KEY` or `GROQ_API_KEY`, `LOCAL_EMBEDDING_MODEL`,
`EMAIL_SEND_ENABLED` (off by default), `SMTP_*` (Mailtrap sandbox or Gmail app password), `UPLOAD_MAX_BYTES`, `MALWARE_SCANNER`, `PROSPECT_AI_TOKEN_BUDGET`, `ESTIMATION_HOLIDAYS`.
Secrets live only in the git-ignored `.env`.

## Develop
```bash
make lint typecheck test       # unit tests
make test-integration          # needs the stack running
make migration-check           # upgrade, downgrade, upgrade, check for drift
make e2e                       # Playwright against the running stack
make eval                      # RAG and analysis evaluation report
make down
```
Admin metrics (Prometheus text): `GET /api/v1/admin/metrics`.
