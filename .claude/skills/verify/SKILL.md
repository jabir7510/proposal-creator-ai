---
name: verify
description: Run and observe the proposal platform (API and web) to verify a change at its real surface.
---
## Running stack
`docker compose ps`, then drive `http://127.0.0.1:8000/api/v1/health/ready` and web on `:5173`.
The API image is built, not mounted: if new routes return 404, it is older than the working tree.

## Isolated run (does not touch the shared stack)
1. Copy `backend/{app,alembic,alembic.ini}` to a temp directory (no `.env` there).
2. `docker run -d --rm` a throwaway `postgres:15.15-alpine` and `redis:7.4.2-alpine` on spare ports.
3. Export `APP_ENV=test AI_PROVIDER=fake DATABASE_URL REDIS_URL JWT_SECRET_KEY APP_SECRET_KEY
   PUBLIC_INTAKE_WORKSPACE_SLUG`.
4. `backend/.venv/bin/alembic upgrade head && alembic check`.
5. Seed workspaces, users and memberships with SQL (Argon2 hash from the venv). No seed script yet.
   Use `@example.com` emails.
6. `uvicorn app.main:create_app --factory --port 28000`; drive with httpx; remove containers after.

## Worth probing
401/403/404/405 envelope, cross-workspace 404, If-Match 428/412, null in PATCH, malformed cursor,
CSRF, refresh replay, rate limit, oversized body. A 500 closes the keep-alive connection.
