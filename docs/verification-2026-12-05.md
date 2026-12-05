# Verification: Phase 1 working-tree snapshot (2026-12-05, about 16:08 IST)

Verdict: FAIL. Run against an isolated API with throwaway PostgreSQL and Redis.
The code was uncommitted and may have changed since.

## Fix list
| # | Observed | Where | Fix |
|---|---|---|---|
| 1 | `PATCH /prospects/{id}` with `{"consent_status": null}` returns 500 (NotNullViolation) | `schemas/prospects.py`, `services/prospects.py` | Reject null for non-nullable fields; check every PATCH schema |
| 2 | List cursor with valid date and bad ID returns 500 | `repositories/prospects.py` | Validate the ID inside `decode_cursor`; return 400 |
| 3 | `contact.created` audit row has NULL `entity_id` | `services/prospects.py` `_contact` | Set `id=uuid.uuid4()` |
| 4 | Unknown route and 405 return `{"detail":...}`, not the envelope | `core/errors.py` | Handle `HTTPException` and unhandled errors |
| 5 | Two concurrent refreshes give 200 and 401; after a replay the newest token is also rejected | by design server-side | Frontend must single-flight refresh across tabs |
| 6 | After repeated bad logins, the correct password gets 429 | `api/v1/auth.py` | Key the email limit by email+IP, or add backoff |
| 7 | 20 MB bodies are read in full before rejection | `main.py` | Add a body size limit |
| 8 | Health latency rose from 1.5 ms to 22.9 ms during 15 concurrent logins | `services/auth.py` | Likely Argon2 on the event loop; use `asyncio.to_thread` |

Minor: `javascript:` website is rejected with the misleading message "has an invalid port"; a NUL byte
in `company_name` is silently removed.

## Held up
Login and cookie flags; CSRF 403; IP-address website rejected; extra fields 422; cross-workspace read
and patch 404 and empty list; reviewer create 403; sales on admin and audit routes 403; If-Match
428/412; 8 concurrent patches gave exactly one success; duplicate contact 409; limit over 100 is 422;
chat wrong token 404; migration applied with no drift; no password or JWT found in the API log.
Local p95: list 5.9 ms, detail 8.2 ms, dashboard 4.9 ms (nearly empty database).

## Not verified
Frontend flows (no Phase 1 UI at audit time), the running Compose API (older build: Phase 1 routes
404), admin user management behaviour, chat completion into a lead, workers.
