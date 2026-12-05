"""Deterministic proposal renderer (spec 9, ADR 0012).

Reads only validated `ProposalContent` JSON and `assets/brand/tokens.yaml`. It never imports or
calls the AI provider (a test enforces this) and never re-estimates or rewrites content.
"""

RENDERER_VERSION = "pptx-renderer-1.0.0"
