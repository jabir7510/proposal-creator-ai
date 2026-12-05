# ADR 0007: AI provider interface and model configuration

Status: Accepted (2026-12-05)

## Context
No Gemini key is available during the initial build. `gemini-4-argon`, the spec's reasoning default, is listed by Google as deprecated (checked 2026-12-05).

## Decision
A provider interface with `fake` (deterministic, allowed only in local/test) and `gemini`. Both analysis and reasoning default to `gemini-3.8-flash`. Embeddings use `gemini-embedding-2` with its text-prefix convention and an enforced token limit; the returned dimension is verified. No silent fallback between providers or models.

## Consequences
Results from the fake provider prove pipeline behaviour only. Semantic quality stays unverified until a live run.
