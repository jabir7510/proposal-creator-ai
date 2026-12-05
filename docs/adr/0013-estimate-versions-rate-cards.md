# ADR 0013: Estimate versions, rate-card lifecycle and scheduling model

Status: Accepted (2026-12-05, track T3; renumber at merge if 0013 is taken)

## Context
Phase 6 needs editable WBS rows, reproducible results (ADR 0009) and a rate card that sales users
cannot change. The spec does not say how edits, versions and rate-card changes interact.

## Decision
- **Estimate versions.** Each prospect has at most one `current` estimate (partial unique index);
  older versions are `superseded` and read-only. Every edit (task, costs, discounts, start date,
  headcount, notes) validates the whole WBS and recalculates the stored result in the same
  transaction with the currently approved rate card, so a stored result always matches its inputs
  and `input_hash`. `Recalculate` freezes the current version and creates the next one; a WBS draft
  job also creates a new version and carries commercial inputs over. Optimistic locking uses the
  estimate's `version_id_col` as the ETag for all child edits.
- **Rate cards.** `draft -> approved -> retired`; approved and retired cards are immutable; at most
  one approved card per workspace (approving retires the previous one). New versions are copies.
  The four-eyes rule (approver differs from creator) is a setting,
  `RATE_CARD_REQUIRES_SECOND_APPROVER`, default `false`, because the demo seed has a single user
  with `rate_card:manage`; the seeded sample card is recorded as created by the admin and approved
  by the approver. A missing approved card, or a missing rate for any role/seniority the WBS uses,
  yields `commercial_estimate_pending` with every money field `None`.
- **Scheduling.** Capacity pools are `role_key:seniority`, headcount defaults to the role's
  `default_allocation` (PM and DevOps 0.5, SME 0.25) and can be overridden per estimate. Serial
  schedule generation with fluid daily capacity: a task uses at most min(8 h, pool capacity) per
  working day, ready tasks are ordered by (earliest start, phase order, code). Weeks are counted
  from the Monday of the start week. Holidays come from `ESTIMATION_HOLIDAYS`.
- **Rounding.** Task hours are quantized to 0.01 h per task line (PERT included); money is rounded
  `ROUND_HALF_UP` at role-line cost, contingency and each discount line, so sums are exact and
  independent of task order. Percent discounts are capped by `ESTIMATION_MAX_DISCOUNT_PCT` of the
  base subtotal; recurring third-party costs are listed as an assumption, not added to totals.

## Consequences
List scheduling can show timing anomalies (a shorter low scenario is not guaranteed to finish
earlier in every graph); effort and money are monotonic low <= base <= high and tested as such.
