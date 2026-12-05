# Known limitations and hardening tasks

This is a demonstration build. Everything below is stated so that nobody mistakes it for a
production system.

## What is not verified
| Area | Status | What closes it |
|---|---|---|
| AI quality | Only the deterministic **fake provider** has run. It matches text; it does not understand. All numbers in `docs/rag-evaluation-report.md` prove pipeline behaviour, not model quality. | Add `GEMINI_API_KEY`, set `AI_PROVIDER=gemini`, re-run `scripts/evaluate_rag.py` and review outputs with an AInsurtech SME. |
| Gemini integration | `providers/ai/gemini.py` is written against the `google-genai` SDK but has never called the live API. | Same as above; expect prompt and schema tuning. |
| Semantic retrieval | Fake embeddings are hashed bags of words. Synonyms and paraphrases are not matched. | Live `gemini-embedding-2` embeddings (3072 dimensions), then re-evaluate. |
| Capability fit | Catalogue records carry only what the public website states (names, categories), so most fit rows read "Requires confirmation". This is the required behaviour, not a bug. | An AInsurtech reviewer fills in verified features, integrations and exclusions per capability and approves them. |
| Real email | Only Mailpit (local capture) has received mail. No Gmail or corporate SMTP. | Configure SMTP credentials in `.env` (never in code), keep `EMAIL_SEND_ENABLED` off until approved. |
| OCR | Scanned PDFs are marked `ocr_required` and not indexed. There is no OCR engine. | Add Tesseract or a Gemini vision fallback, behind the same validation. |
| Malware scanning | The ClamAV hook is tested only against a fake clamd; the default scanner is `none`. | `docker compose --profile scan up -d clamav` and `MALWARE_SCANNER=clamav`. |
| PDF conversion test | The LibreOffice pytest is skipped on hosts without LibreOffice. Conversion is verified inside the documents worker image and by `make smoke`. | Run that test inside the documents image in CI. |
| Worker crash mid-send | Covered by tests that simulate the crash; never tested by killing a real worker. A crashed delivery waits for the Redis visibility timeout (1 hour) before it is flagged for review. | Chaos test in staging. |

## Deliberate simplifications
- **One region, one node.** Single PostgreSQL, Redis, Milvus (standalone) and Garage node. No
  backups, replication or failover.
- **Observability.** Structured JSON logs with correlation IDs, and an admin metrics endpoint.
  No OpenTelemetry traces or error tracker (ADR 0014).
- **Registrable domain** for the crawler is approximated without the public suffix list.
- **Rate limits** are fixed-window counters in Redis. They fail closed if Redis is down.
- **Brand.** The logo is extracted unchanged from the official company-profile PDF; its use is
  pending AInsurtech approval. Aptos is not available on Linux, so slides use Carlito (OFL).
- **Holidays** are a configurable list (`ESTIMATION_HOLIDAYS`); there is no regional calendar.
- **Taxes** are excluded from totals and stated as an assumption.
- **API paths** for approval use `/submit`, `/approve`, `/email-draft`, `/email-deliveries/{id}/send` instead of the
  spec's `submit-for-approval` and `send-email` (ADR 0011).

## Hardening tasks before any production use
1. Live-model evaluation with an SME, prompt tuning, and a quality gate in CI.
2. Secrets in a secret manager; rotate `JWT_SECRET_KEY` and `APP_SECRET_KEY`; TLS everywhere.
3. SSO (OIDC) instead of local passwords; MFA for approvers and admins.
4. Backups and restore drills for PostgreSQL, object storage and Milvus.
5. Retention schedule enforced by a periodic job (documents, crawl pages, analysis evidence).
6. OpenTelemetry tracing and alerting on queue age, failed jobs and `needs_review` emails.
7. Penetration test of upload, crawler (SSRF) and email paths.
8. Accessibility audit with a screen reader; the UI is keyboard-navigable and labelled but not
   formally audited.
9. Load test against the targets in CLAUDE.md section 5 with realistic document sizes.
