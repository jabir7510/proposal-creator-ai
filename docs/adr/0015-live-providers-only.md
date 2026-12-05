# ADR 0015: The running app uses live providers only

## Status
Accepted, 2026-12-05. Amends ADR 0007 (AI provider) and ADR 0011 (local Mailpit sink).

## Decision
- The application ships with one AI provider: Gemini. `AI_PROVIDER` is removed. A missing
  `GEMINI_API_KEY` fails on first use locally and at startup validation outside local/test.
- The deterministic AI double and its generators live in `backend/tests/fakes/` and are injected
  by `tests/conftest.py` through `app.providers.ai.set_ai_provider`. Tests never call the live
  model and never read developer secrets (CLAUDE.md section 9 still holds).
- Mailpit is removed from Compose. Email always goes through the configured SMTP server:
  Mailtrap's sandbox while testing, Gmail with an app password for real delivery. Unit and
  integration tests keep the in-memory `FakeEmailProvider`.
- The interface no longer shows "demonstration" banners. Generated proposals keep the review
  label required by the spec until AInsurtech approves the template.

## Consequences
- Every analysis, estimate draft and `make eval` run spends Gemini credits; `make e2e` and
  `make smoke` exercise the live model and the Mailtrap sandbox.
- Vectors created by the old in-app fake embedder must be rebuilt after the key is added
  (`make reset-demo && make seed`).
