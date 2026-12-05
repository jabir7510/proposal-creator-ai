# ADR 0016: Self-service password reset by email

## Status
Accepted, 2026-12-05.

## Decision
- `POST /api/v1/auth/password-reset` always answers 202 with the same message, so it cannot be
  used to discover accounts. Limited to 10 per IP and 3 per email+IP per 15 minutes.
- The request writes a `password_reset_requests` row and an outbox event in one transaction; the
  email worker (`email.password_reset`) creates the token, stores only its SHA-256 hash and sends
  the link. No mail is sent inside a request.
- The token is in the URL fragment (`/reset-password#token=...`), so it never reaches server
  logs or Referer headers. Links expire after `PASSWORD_RESET_MINUTES` (default 30) and work once.
- `POST /api/v1/auth/password-reset/confirm` sets a 12+ character password, retires all open
  requests and revokes every refresh token of the user. Both steps are audited.
- Reset emails are transactional and not gated by `EMAIL_SEND_ENABLED`, which guards proposal
  emails only. Links point at `PUBLIC_WEB_URL`.
