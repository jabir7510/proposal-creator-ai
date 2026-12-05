# AInsurtech Proposal AI (demo)

> Demonstration system, subject to AInsurtech review and approval. AInsurtech has not approved,
> endorsed or deployed it. Use synthetic data only.

Specification: [`ainsurtech_ai_proposal_platform_architecture.md`](ainsurtech_ai_proposal_platform_architecture.md) ·
Plan: [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md) · Decisions: [`docs/adr/`](docs/adr/README.md)

## Stack
React + TypeScript (Vite) frontend; Python FastAPI API and Celery workers; PostgreSQL; Redis;
Garage (S3) for files; Milvus for vectors; Mailpit captures email locally.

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
| Captured email | http://localhost:18025 |

Host ports are shifted (Postgres 15432, Redis 16379, Garage 13900) to avoid clashing with
other local projects. All ports bind to 127.0.0.1 only.

## Develop
```bash
make lint typecheck test       # unit tests
make test-integration          # needs the stack running
make migration-check           # upgrade, downgrade, upgrade, check for drift
make down
```
