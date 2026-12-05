# ADR 0011: Approval-gated idempotent email

Status: Accepted (2026-12-05)

## Context
Duplicate or unapproved sends are unacceptable.

## Decision
SMTP adapter behind an interface; `EMAIL_SEND_ENABLED=false` by default; a local capture server for tests. Each delivery has an idempotency key and a persisted state. The worker re-verifies approval and checksum just before sending. If the outcome is unknown after a crash, the delivery goes to review and is not resent automatically.

## Consequences
SMTP cannot guarantee exactly-once, so the system prefers a manual check over a duplicate.

## Implementation notes (phase 8, 2026-12-05)
- Endpoints: `POST /proposals/{id}/submit|approve|reject` (spec 12 lists `submit-for-approval`);
  email is a resource: `PUT /proposals/{id}/email-draft`, `GET /proposals/{id}/email-deliveries[/{did}]`,
  `POST .../{did}/send` (Idempotency-Key required, 202) and `POST .../{did}/cancel`
  (spec 12 lists `send-email`). `GET /proposals/{id}/approval` returns binding, history and links.
- State `needs_review` is added to the spec's delivery states (CLAUDE.md section 12).
- The draft email is replaced whole (PUT) without an ETag: it is editable only in `draft`, under a
  proposal row lock, and is frozen from submission on. Cancelling a pending or approved email
  invalidates the approval; re-submitting from `approved` (after a failed or cancelled send)
  writes an `invalidated` event first.
- SMTP is contacted only after the single `queued -> sending` commit. Connect failures happen
  before that and are retried (bounded); definite 4xx/5xx replies end in `failed`; anything else,
  and any delivery found in `sending` on a later attempt, ends in `needs_review`. A job left
  `running` by a crashed worker is recovered by the email task before `run_job` (which would skip it).
- Migration 0007 adds partial unique indexes: one open (draft/pending/approved) email per proposal,
  and one queued/sending/sent/needs_review email per approval event.

## Addendum (Phase 9): resolving `needs_review`
A delivery whose outcome is unknown (worker crashed after `sending` was persisted) is never
resent automatically. A user with `proposal:send` checks the mailbox or provider log and records
the outcome through `POST .../email-deliveries/{id}/resolve-review` with a note:
`needs_review -> sent | failed`. This extends the CLAUDE.md state table with a manual-only edge;
the change is audited (`email.review_resolved`) and never contacts SMTP.
