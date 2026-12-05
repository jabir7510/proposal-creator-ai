# ADR 0004: Local authentication

Status: Accepted (2026-12-05)

## Context
The demo needs login for a small team without an external identity provider.

## Decision
Argon2id password hashes. Short-lived access JWT held in memory by the browser. Rotating refresh token in an httpOnly SameSite cookie, stored hashed, with reuse detection and CSRF protection. Login is rate limited.

## Consequences
SSO is deferred; `users` keeps room for an SSO subject.
