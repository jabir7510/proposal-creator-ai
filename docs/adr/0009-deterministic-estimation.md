# ADR 0009: Deterministic estimation

Status: Accepted (2026-12-05)

## Context
Prices and schedules must come from application code (spec 7 stage 6, 8).

## Decision
Pure `Decimal` domain code with an explicit estimator version. Calendar ranges come from dependency- and capacity-constrained scheduling over working days. Low/base/high vary effort and contingency, never rates. Without an approved rate card the result is `commercial estimate pending`.

## Consequences
Every estimate input is snapshotted so results can be reproduced.
