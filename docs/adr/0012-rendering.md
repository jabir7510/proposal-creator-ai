# ADR 0012: Deterministic PPTX and PDF rendering

Status: Accepted (2026-12-05)

## Context
Rendering must not call the model or change approved wording (spec 9).

## Decision
`python-pptx` renders validated proposal JSON using versioned design tokens. LibreOffice in the documents worker produces PDF and previews. Overflow is checked with font metrics. Aptos is not available on Linux, so a metric-checked substitute font is used and documented.

## Consequences
Slides may differ slightly in PowerPoint on Windows; the approved PDF is the reference.
