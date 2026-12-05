# ADR 0010: Immutable revisions and approval binding

Status: Accepted (2026-12-05)

## Context
Only the exact approved artefact may be sent (spec 1.2, 9.3, 10).

## Decision
Proposal revisions are immutable and hashed canonically. An approval binds the revision hash, artefact checksum, recipient, subject and body. Any edit creates a new revision and invalidates approval. The approver must differ from the submitter by default (configurable). Approval history is append-only.

## Consequences
A small team needs two accounts to complete a send.
