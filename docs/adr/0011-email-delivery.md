# ADR 0011: Approval-gated idempotent email

Status: Accepted (2026-12-05)

## Context
Duplicate or unapproved sends are unacceptable.

## Decision
SMTP adapter behind an interface; `EMAIL_SEND_ENABLED=false` by default; a local capture server for tests. Each delivery has an idempotency key and a persisted state. The worker re-verifies approval and checksum just before sending. If the outcome is unknown after a crash, the delivery goes to review and is not resent automatically.

## Consequences
SMTP cannot guarantee exactly-once, so the system prefers a manual check over a duplicate.
