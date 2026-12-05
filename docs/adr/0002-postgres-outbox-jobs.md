# ADR 0002: PostgreSQL is the source of truth; transactional outbox

Status: Accepted (2026-12-05)

## Context
A DB commit followed by a failed queue publish must not lose work.

## Decision
Business state, job state and an `outbox_events` row are committed in one transaction. A publisher claims rows with `FOR UPDATE SKIP LOCKED` and sends IDs to Celery. Tasks are idempotent. SSE reads persisted job state.

## Consequences
Delivery is at-least-once, so every task needs an idempotency key. Redis can be lost without losing business state.
