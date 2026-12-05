# CLAUDE.md: engineering standard for this repository

Work as a senior backend architect. Goal: a complete, demo-ready product that is correct, fast and
small. Every rule here applies to new code and to existing code you touch.

Read first: `ainsurtech_ai_proposal_platform_architecture.md` (spec), `docs/IMPLEMENTATION_PLAN.md`,
`docs/adr/`. Priority on conflict: safety rules (section 7) > spec > ADRs > this file. Record a
deliberate deviation as an ADR.

## 1. How to work
1. Analyse before coding: inputs, outputs, states, failure modes, queries needed, who may call it.
2. Search for an existing helper before writing one. Extend it; never copy it.
3. Build phase by phase (plan file). A phase is done only when section 10 passes. Update the plan.
4. Parallelise: dispatch as many agents/tool calls as have **independent** work (separate modules,
   audits, test suites). Agree on shared contracts (schemas, models, errors) first, and never let two
   agents edit the same file. Migrations are written by one agent at a time.
5. Report honestly: failing tests, skipped steps and unverified behaviour are stated as such.

## 2. Layout and layering
`api` (HTTP only) -> `services` (writes, state transitions, commit) -> `repositories` (queries) and
`providers` (external systems). `domain` is pure: no I/O. `workers` only call services.
No giant files, no catch-all service, no speculative abstractions, no new infrastructure
(Kafka, LangChain, GraphQL, Elasticsearch, Kubernetes).

## 3. Shared building blocks: use these, create each exactly once
| Concern | Where |
|---|---|
| Settings (only place that reads env) | `core/config.py` `get_settings` |
| Errors and error envelope `{error:{code,message,request_id,details?}}` | `core/errors.py` |
| Schemas: `Schema` (output), `InputSchema` (`extra="forbid"`), `Page[T]`, cursors | `schemas/common.py` |
| DI aliases, auth, `require(Permission)`, `ExpectedVersion`, `etag` | `api/deps.py` |
| Roles and permissions | `core/permissions.py` |
| Passwords, JWT, opaque tokens | `core/security.py` |
| Model mixins, `enum_column`, constraint naming | `models/mixins.py`, `db/base.py` |
| Audit rows (same transaction as the change) | `services/audit.py` `record` |
| Rate limiting | `services/rate_limit.py` |
| Correlation ID, security headers, logging | `observability/` |

Still to build, once each, before a second caller needs it: scoped `get_or_404`, cursor pagination
query helper (`apply_keyset(stmt, model, cursor, limit)` fetching `limit+1`), job model and state
transitions, outbox writer and publisher, base Celery task (idempotency, retry, progress, safe
error), idempotency-key store, S3 adapter, AI provider, vector repository, crawler fetcher.

**Responses:** success returns the typed Pydantic model (lists return `Page[T]`); errors return only
the envelope, raised as `AppError` subclasses with a stable `code`. No ad-hoc `JSONResponse`, no
`HTTPException`. Unknown routes, 405 and unhandled exceptions must also use the envelope, and a 500
never exposes internals.

## 4. API contract
- `/api/v1`; kebab-case paths; routers are thin; declare `response_model` and status code.
- Lists: keyset cursor on `(created_at, id)`, default 25, max 100. No offset, no unbounded list.
  A malformed cursor (any part) is 400 `invalid_cursor`, never 500.
- Concurrent edits: `version_id_col` + `ETag` + required `If-Match`; missing 428, stale 412.
- Long work: persist job + outbox row, return `202 {job_id}`. Never crawl, parse, call AI, render or
  send mail inside a request.
- `Idempotency-Key` on job creation, upload completion, generation and send. Same key + same body
  replays the stored response; same key + different body is 409. Enforce with a unique constraint.
- Foreign or missing resource: identical 404.
- PATCH schemas: omitted means unchanged; explicit `null` for a non-nullable field is 422, never 500.
- Register handlers for `HTTPException`, `IntegrityError` and unhandled `Exception` so every response
  uses the envelope.
- Reject request bodies over 1 MiB before parsing (files go to storage by presigned URL).

## 5. Performance rules (backend)
Targets locally: p95 reads < 200 ms, writes < 400 ms, job creation < 300 ms. Measure, don't assume.
- No repeated database hits. Load once and pass the object down. No query inside a loop.
- Relationships stay `lazy="raise"`; load with `selectinload`/`joinedload` explicitly.
- Select only needed columns for lists and dashboards; aggregate in SQL (`GROUP BY`), not Python.
- Bulk insert/upsert (`insert().on_conflict_*().returning`) instead of per-row add + flush.
- Dashboard and proposal endpoints have query-count tests with a fixed upper bound.
- Index every new filter/sort path and foreign key in the same migration.
- One session per request; one transaction per business operation; never hold a transaction or row
  lock across an external call.
- Set primary keys explicitly (`id=uuid.uuid4()`) whenever the ID is used before flush (audit rows,
  outbox payloads): column defaults are `None` until then.
- Never block the event loop: Argon2 hashing/verification, boto3, parsing and other sync work go
  through `asyncio.to_thread` or a worker.
- Reuse clients (engine, Redis, httpx, S3, Milvus, AI) created once per process and closed on
  shutdown. Every external call has a timeout, bounded concurrency and bounded retry with jitter.
- Run independent I/O with `asyncio.TaskGroup`, but never share one `AsyncSession` between tasks.
- Cache only immutable or versioned data (parse by checksum+parser version, embeddings by
  model+dimensions+text hash, pages by content hash). Never cache authorization decisions across
  requests.

## 6. Handle every scenario
For each function, decide and test what happens for: empty/missing/oversized/malformed input;
Unicode and whitespace; duplicate and retried calls; concurrent writers; wrong state transition;
not found; wrong role; wrong workspace/prospect; dependency timeout, 429, 5xx; partial failure and
worker crash mid-task; cancelled request.
- Catch only exceptions you can handle; never swallow; log type and context, not secrets.
- State changes go through one transition function per entity with an explicit allowed-transition
  table; anything else is 409. Terminal states are final.
- Celery: messages carry IDs only; at-least-once, so every task is idempotent and re-reads state
  first. Retry transient errors only; invalid files and policy violations fail permanently with a
  safe error code. Persist progress in PostgreSQL before notifying.

## 7. Safety rules (non-negotiable)
- **JWT auth:** HS256 pinned, required claims, `typ` checked, short-lived access token held in memory;
  rotating refresh token in an httpOnly SameSite cookie, stored hashed, family revoked on reuse,
  CSRF protection on cookie-authenticated routes, login rate limited.
- Workspace comes from the verified token plus membership, never from the request. Every repository
  function takes the workspace scope; child tables use composite `(workspace_id, id)` foreign keys.
- Vector filters are built only inside the vector repository; a prospect search without a prospect ID
  raises.
- Uploads and web pages are untrusted data: check signature, size, archive expansion; crawler blocks
  private/reserved IPs after DNS resolution and on every redirect.
- Model output is validated by Pydantic with bounded repair; the model gets no tools and never sets
  price, date, recipient, permission or tenancy. Claims need evidence or an explicit assumption.
- Money and effort are `Decimal`/`NUMERIC`. No approved rate card means "commercial estimate pending".
- Renderer reads validated JSON and never calls AI. Approved revisions are immutable.
- Email: disabled by default; needs approval of the exact revision, artefact checksum, recipient,
  subject and body; re-verified before send; unknown outcome goes to review, never auto-resend.
- Secrets only in ignored `.env`. Never log credentials, tokens, presigned URLs or document text.

## 8. Frontend: the user must never feel lag
- TanStack Query for all server state; query-key factory per feature; no `useEffect` fetching.
- One `QueryClient` for the app lifetime (never a default parameter that rebuilds on render).
  Do not retry 4xx.
- One API client: typed from OpenAPI, maps the error envelope, wraps network/abort/non-JSON errors,
  has timeouts, passes `signal`.
- **Refresh is single-flight** per tab and locked across tabs (`navigator.locks`); a second refresh
  with the same cookie revokes the session. Retry a request once after refresh; refresh failure
  clears cache and goes to login. No loops. Must survive StrictMode.
- Job progress: fetch-based SSE (`EventSource` cannot send the token), reconnect with backoff, read
  persisted job first, fall back to polling, stop on terminal state, invalidate only what changed.
- Presigned uploads use XHR (progress, abort) and never send the bearer token to storage.
- Lazy-load routes and heavy views; error boundary and Suspense per route; skeletons, not blank
  screens; keep previous data while paginating; prefetch on hover; virtualise long tables.
- Debounce search (300 ms) with abort; autosave only dirty fields.
- Optimistic updates only for reversible actions; never for approve or send. Disable double submit.
- Every view handles loading, empty, error (with request ID), forbidden and stale-version states.
- React Hook Form + Zod; map 422 `details[].field` to form errors. Keyboard accessible, labelled.
- Keep file bytes out of state and browser storage; never store tokens in `localStorage`.

## 9. Tests (pytest)
- `backend/tests/{unit,integration,security}`; async via pytest-asyncio; Vitest for the frontend.
- Test behaviour and failure paths, not implementation. Parametrise instead of copying tests;
  shared factories and fixtures live in `conftest.py`.
- Mandatory: cross-workspace and cross-prospect denial for every new endpoint and vector query;
  RBAC per role; query counts; idempotent replay; concurrent update; worker retry; SSRF; unsafe
  files; prompt injection; estimator golden tests (same input, same totals); unapproved or modified
  send refused.
- Integration tests use real PostgreSQL/Redis from Compose; external AI and SMTP use fakes/capture.
- Tests never read developer secrets.

## 10. Definition of done
```bash
make lint typecheck test
make test-integration     # stack running
make migration-check      # when models changed
```
Then run the app and drive the changed flow through its real surface (HTTP or browser), including at
least one failure probe. Green tests alone are not proof. Update README, `.env.example`, ADRs, plan.

## 11. Demo completeness
Deliver spec section 19 acceptance criteria 1-14 from a clean start: seeded workspace with one user
per role (two people needed to submit and approve), fictional prospect with synthetic PDF and XLSX,
approved sample capability records and rate card, one rejected file, a prompt-injection document, and
a written demo script. Label outputs "Demonstration proposal - subject to AInsurtech review and
approval". State clearly that fake-AI results prove pipeline behaviour, not model quality.

## 12. Fixed defaults (do not reinvent per module)
- Time: UTC in storage and API (ISO 8601); display in workspace time zone. Scheduling uses Monday to
  Friday, 8 hours per day, configurable holidays.
- Money: store `NUMERIC(14,2)` plus ISO currency; round `ROUND_HALF_UP` only at line totals.
- Deletion: prospects are archived; documents are soft-deleted, then a job removes objects and
  vectors and writes an audit row. Audit, approvals and approved revisions are never deleted.
- Jobs: `queued -> running -> succeeded | failed | cancelled`; `running -> queued` only for retry.
- Email: `draft -> approval_pending -> approved -> queued -> sending -> sent | failed |
  needs_review`; `cancelled` from any state before `sending`.
- Presigned URLs: upload 10 min, download 5 min. Upload default maximum 25 MB, configurable.
- Rate limits: login limited per IP and per email+IP, so one attacker cannot lock out a victim.
  Public chat, job creation and send are limited too.
- Audit action names are `entity.verb_past` (`prospect.updated`).
- Fake AI output is derived deterministically from input hashes, so tests are repeatable.
- Preview means page images rendered from the same PDF that will be sent.
- Frontend budgets: initial JS under 250 KB gzipped; feedback to any click within 100 ms.
- Language is English only; support current Chrome, Edge, Firefox and Safari.
