# Implementation plan

Specification: `../ainsurtech_ai_proposal_platform_architecture.md`. Decisions: [`adr/`](adr/README.md).

## Repository inspection (2026-12-05)
The repository contained only the specification. It was not a Git repository.

## Milestones
A phase starts only after the previous exit proof passes (format, lint, types, migrations, tests).

| Phase | Scope | Exit proof | Status |
|---|---|---|---|
| 0 | Tooling, settings, logs, Compose, health checks, CI | One command starts the stack; health checks pass | Done 2026-12-05 |
| 1 | Auth, RBAC, workspaces, prospects, audit, chat intake, UI | RBAC and cross-workspace tests; query counts | Done 2026-12-05 |
| 2 | Presigned uploads, validation, dedupe, scan hook | Unsafe files rejected with reasons | Done 2026-12-05 (track T1; `make_demo_files.py`; ClamAV hook unverified against a live clamd) |
| 3 | SSRF-safe crawler, parsers, outbox, Celery, SSE | SSRF, provenance and restart tests | Done 2026-12-05 (track T1; crawl = `jobs` row + `crawl_pages`; extracted JSON in the uploads bucket; indexing task owned by the RAG track) |
| 4 | Capability review, chunking, embeddings, Milvus hybrid search | Isolation tests; saved RAG evaluation | Done (T2, fake provider): real-Milvus isolation tests, `docs/rag-evaluation-report.md`; live Gemini embeddings unverified |
| 5 | Profile, requirements, capability fit, solution | Injection and unsupported-claim tests | Done (T2, fake provider): citation validation, injection, determinism tests; live model quality unverified |
| 6 | WBS, rate cards, deterministic estimator, editor | Golden and property tests | Done 2026-12-05 (track T3, ADR 0013) |
| 7 | Logo, template, proposal JSON, PPTX/PDF | 8-14 slides, no overflow, no AI at render | Done 2026-12-05 (track T4): logo extracted from the company-profile PDF; Carlito font; phase end_week treated as exclusive; analysis and estimate read stubs return None, so content shows pending sections until those tracks merge |
| 8 | Revisions, approval, email | Unapproved or modified sends refused; no duplicates | Done 2026-12-05 (T5; proposal rows seeded by test helper until phase 7 merges) |
| 9 | Rate limits, quotas, retention, observability, E2E, demo script | Spec section 19 criteria 1-14 from a clean start | Done 2026-12-05: rate limits, AI budget, metrics, reset, smoke test, demo script; clean-start reset+seed+smoke passed |

| 10 | Local embeddings, Gemini or Groq generation, capped analysis, reindex, display currency (ADR 0017, 0018) | Unit, integration and security tests; live Groq run; reindex on the stack | Done 2026-12-05; open: browser walk-through, approval and email delivery re-test, `make eval` / `make smoke` |

## Conflicts and unsupported assumptions
| Issue | Default taken |
|---|---|
| `gemini-4-argon` is listed as deprecated | `gemini-3.8-flash` for analysis and reasoning |
| Embedding models truncate long input | Embeddings are local (ADR 0017); over-long input is refused |
| Provider filter uses `catalog_status`, absent from the suggested schema | Add the field |
| Presigned URLs built with the internal storage host fail in a browser | Separate public endpoint setting |
| API list lacks user admin, WBS editing, evidence, job and audit endpoints | Add them |
| Aptos fonts are not available on Linux | Documented substitute |
| Host ports 5432, 6379, 7070, 9000, 9001 are used by other projects | Publish on other ports |

## Risks
- Disk: resolved. `/data` partition added; Docker storage moved there (`infra/host/`).
- Memory: about 7 GB available; Milvus runs standalone with low worker concurrency.
- Semantic retrieval and model quality have not been scored on a labelled set with live models.
- Product features must not be inferred from names; capability records need human review.

## Missing configuration
| Item | Effect until provided |
|---|---|
| Key of the selected provider (`GEMINI_API_KEY` or `GROQ_API_KEY`) | Analysis and AI drafting jobs fail with `ai_key_missing` |
| SMTP username and app password | Email stays disabled; local capture server only |
| Approved rate card | "Commercial estimate pending" |
| Brand permission and official colours | Output labelled as demonstration |
| Crawler contact address | Placeholder in user agent; set before crawling real sites |

## Verification findings (docs/verification-2026-12-05.md)
All eight findings and both minor items have regression tests and were re-probed over HTTP against
the Compose API on 2026-12-05. Finding 5 (concurrent refresh) is handled in the frontend client.
Finding 8: health latency during 15 concurrent logins fell from 22.9 ms to 9.7 ms; Argon2 now runs
in threads, but still competes for CPU.
