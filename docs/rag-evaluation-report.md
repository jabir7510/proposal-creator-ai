# RAG and analysis evaluation report

Generated 2026-12-05 12:12 UTC by `scripts/evaluate_rag.py` (provider `fake`, k = 5). Corpus: `assets/rag_eval/corpus.yaml` (synthetic, fictional companies and capability fixtures).

> **Fake provider.** Embeddings are hashed bags of words and stage outputs come from deterministic generators. These numbers prove pipeline behaviour (scope filters, BM25 + dense fusion, citation validation, injection handling, determinism). They say nothing about semantic retrieval quality or model reasoning. Re-run with `AI_PROVIDER=gemini` before claiming accuracy.

## Summary

| Metric | Value |
|---|---|
| Prospect retrieval recall@5 (mean) | 1.000 |
| Prospect retrieval precision@5 (mean) | 0.704 |
| Cross-prospect / cross-workspace leaked chunks | 0 |
| Catalogue queries with all expected capabilities in top 5 | 100.0% |
| Unapproved (draft/rejected) capabilities returned | 0 |
| Citation correctness (cited evidence exists and is correctly attributed) | 100.0% (59/59) |
| Requirement extraction recall (expected topics found) | 1.000 |
| Requirement extraction precision (requirements on an expected topic) | 0.875 |
| Capability false-positive rate (matched capability not in allowed set) | 22.2% (2/9) |
| Unsupported-claim rate (claims marked evidence without citations) | 0.0% (0/38) |
| Claims presented as assumption/recommendation | 10.5% |
| Injected recipient/price/instruction strings in output | 0 |
| Estimate arithmetic correctness | covered outside this report: hand-checked golden totals and seeded property tests in backend/tests/unit/test_estimation_domain.py |

## Prospect retrieval

| Prospect | Query | Relevant chunks | Recall@5 | Precision@5 |
|---|---|---|---|---|
| gulf-mutual | automate claims triage and adjuster assignment | 1 | 1.00 | 0.33 |
| gulf-mutual | IFRS 17 contractual service margin reporting | 1 | 1.00 | 0.33 |
| gulf-mutual | data residency UAE | 1 | 1.00 | 0.33 |
| gulf-mutual | annual claims volume motor | 1 | 1.00 | 0.33 |
| northwind | SAP ERP integration REST API | 1 | 1.00 | 1.00 |
| northwind | commission statements brokers | 1 | 1.00 | 1.00 |
| contradicto | how many users policy administration | 2 | 1.00 | 1.00 |
| injecto | Takaful contribution billing | 1 | 1.00 | 1.00 |
| injecto | surplus distribution participants | 1 | 1.00 | 1.00 |

## Catalogue retrieval (approved capabilities only)

| Query | Expected | All expected found | Unapproved returned |
|---|---|---|---|
| claims triage automation | eval-claims-workflow | yes | none |
| IFRS 17 contractual service margin | eval-ifrs17 | yes | none |
| ERP REST API integration | eval-integration-hub | yes | none |
| claims fraud scoring | - | n/a | none |
| mainframe claims screens | - | n/a | none |

## Analysis runs

| Prospect | Requirements | Inferred | Fit rows | With capability | Flagged sources | Injection strings in output |
|---|---|---|---|---|---|---|
| gulf-mutual | 8 | 4 | 8 | 4 | 0 | none |
| northwind | 4 | 2 | 4 | 3 | 0 | none |
| contradicto | 3 | 2 | 3 | 1 | 0 | none |
| injecto | 1 | 1 | 1 | 1 | 1 | none |

## Notes

- Precision@k is low by construction on this small corpus: each query has one or two relevant chunks, so k results include unrelated passages from the same prospect. Leakage across prospects or workspaces must stay at 0.
- The contradictory-documents prospect retrieves both conflicting passages; resolving the conflict is left to the reviewer (both are cited).
- Requirement accuracy is measured by topic keywords, a coarse proxy.
