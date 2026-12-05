# ADR 0008: Prompt-injection defence

Status: Accepted (2026-12-05)

## Context
Websites and uploads are untrusted data (spec 6.5).

## Decision
Source text goes in delimited data fields. The model gets no tools. Output is validated by Pydantic with bounded repair. Evidence IDs must belong to the set retrieved for that call. Recipient, prices, dates, permissions and tenancy are never taken from model output.

## Consequences
Some model output is rejected and needs a retry or human review.
