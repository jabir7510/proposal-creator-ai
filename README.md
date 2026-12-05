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

## Develop
```bash
make lint typecheck test       # unit tests
make test-integration          # needs the stack running
make migration-check           # upgrade, downgrade, upgrade, check for drift
make down
```

## Approval and email
Sales saves the email draft and submits; a different approver approves the exact revision, PDF
checksum, recipient, subject and message, then sends. Sending is off by default: set
`EMAIL_SEND_ENABLED=true` in `.env` and run a worker for the `email` queue. Locally, mail goes to
Mailpit (http://localhost:18025) with no credentials. Any edit after approval blocks the send.
