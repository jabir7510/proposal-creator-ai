# ADR 0003: Tenant isolation and role-based access

Status: Accepted (2026-12-05)

## Context
Prospect data must never cross workspaces or prospects (spec 6.2, 17).

## Decision
The workspace comes only from the verified token plus a membership lookup. Repositories require a scope object. Child tables carry `workspace_id` with composite foreign keys, so the database rejects cross-tenant links. Resources outside the caller's scope return 404. Permissions for the four roles are defined in one table and checked server-side.

## Consequences
PostgreSQL row-level security is not used in the MVP and is listed as production hardening.
