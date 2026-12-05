"""Fits the analysis stages into a provider's per-request token limit (pure: no I/O).

Used only when the provider sets `max_input_tokens`: sources are dropped from the bottom of the
ranking, the requirement and fit stages are split into batches whose results are merged, and long
requirement text is shortened in the solution context.
"""

import re
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel

from app.providers.ai.base import (
    SourceText,
    StructuredRequest,
    estimate_tokens,
    render_sources,
    request_tokens,
)

# Room kept for a citation repair, which adds a sentence and the rejected IDs to the request.
REPAIR_HEADROOM = 400
MAX_REQUIREMENT_BATCHES = 3
FIT_BATCH_SIZE = 8
FIT_SOURCES_PER_BATCH = 8
MAX_REQUIREMENTS = 40
MAX_EVIDENCE_IDS = 8
_NON_WORD = re.compile(r"\W+")


def source_cost(source: SourceText) -> int:
    return estimate_tokens(render_sources((source,)))


def overhead(task: str, instructions: str, context: dict[str, Any], schema: type[BaseModel]) -> int:
    """Tokens of a call before any source is added."""
    request = StructuredRequest(
        task=task, prompt_version="x" * 40, instructions=instructions, context=context
    )
    return request_tokens(request, schema) + REPAIR_HEADROOM


def fit_sources(
    sources: Sequence[SourceText], used: int, limit: int
) -> tuple[tuple[SourceText, ...], int]:
    """Keeps the best-ranked sources that fit; returns (kept, dropped)."""
    kept: list[SourceText] = []
    for source in sources:
        cost = source_cost(source)
        if used + cost <= limit:
            kept.append(source)
            used += cost
    return tuple(kept), len(sources) - len(kept)


def pack_sources(
    sources: Sequence[SourceText], used: int, limit: int, max_batches: int
) -> tuple[list[list[SourceText]], int]:
    """Splits ranked sources into at most `max_batches` requests; returns (batches, dropped)."""
    batches: list[list[SourceText]] = []
    size = used
    dropped = 0
    for source in sources:
        cost = source_cost(source)
        if used + cost > limit:
            dropped += 1  # too large even on its own
        elif batches and size + cost <= limit:
            batches[-1].append(source)
            size += cost
        elif len(batches) < max_batches:
            batches.append([source])
            size = used + cost
        else:
            dropped += 1
    return batches, dropped


def _shorten(text: str, chars: int) -> str:
    return text if len(text) <= chars else text[: chars - 3].rstrip() + "..."


def compact_profile(fields: list[dict[str, Any]], missing: list[str], limit: int) -> dict[str, Any]:
    """The profile as context of the requirement stage, shortened until it fits `limit` tokens."""
    for chars, count in ((300, 25), (160, 15), (100, 10), (80, 5), (60, 0)):
        profile = {
            "fields": [
                {"name": _shorten(f["name"], 60), "value": _shorten(f["value"], chars)}
                for f in fields[:count]
            ],
            "missing_information": [_shorten(m, chars) for m in missing[: min(count, 6)]],
        }
        if estimate_tokens(str(profile)) <= limit:
            break
    return profile


def merge_requirements(batches: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Takes requirements from the batches in turn (so every batch is represented), merging
    duplicates: their evidence is combined and a stated requirement wins over an inferred one."""
    merged: dict[str, dict[str, Any]] = {}
    for position in range(max((len(b) for b in batches), default=0)):
        for batch in batches:
            if position >= len(batch):
                continue
            item = batch[position]
            key = _NON_WORD.sub(" ", item["description"].lower()).strip()
            found = merged.get(key)
            if found is None:
                if len(merged) < MAX_REQUIREMENTS:
                    merged[key] = dict(item)
                continue
            ids = dict.fromkeys([*found["evidence_ids"], *item["evidence_ids"]])
            found["evidence_ids"] = list(ids)[:MAX_EVIDENCE_IDS]
            found["is_inferred"] = found["is_inferred"] and item["is_inferred"]
            found["confidence"] = max(found["confidence"], item["confidence"])
    return list(merged.values())


def solution_context(
    base: dict[str, Any],
    requirements: list[dict[str, Any]],
    fits: list[dict[str, Any]],
    limit: int,
) -> dict[str, Any]:
    """Requirement and fit context of the solution stage, shortened until it fits `limit` tokens:
    first the descriptions, then the number of rows (must-haves are kept longest)."""
    rank = {"must": 0, "should": 1, "could": 2}
    ordered = sorted(requirements, key=lambda r: rank[r["priority"]])
    fit_by_code = {f["requirement_code"]: f for f in fits}

    def build(chars: int, count: int) -> dict[str, Any]:
        chosen = sorted(ordered[:count], key=lambda r: r["code"])
        return {
            **base,
            "requirements": [
                {
                    "code": r["code"],
                    "description": _shorten(r["description"], chars),
                    "category": r["category"],
                    "priority": r["priority"],
                    "is_inferred": r["is_inferred"],
                }
                for r in chosen
            ],
            "fit": [
                {
                    k: fit_by_code[r["code"]][k]
                    for k in (
                        "requirement_code",
                        "capability_name",
                        "match_type",
                        "needs_confirmation",
                    )
                }
                for r in chosen
                if r["code"] in fit_by_code
            ],
        }

    count = len(ordered)
    context = build(200, count)
    for chars in (120, 80, 60):
        if estimate_tokens(str(context)) <= limit:
            return context
        context = build(chars, count)
    while count > 1 and estimate_tokens(str(context)) > limit:
        count = max(1, count * 3 // 4)
        context = build(60, count)
    return context


def interleave(first: Sequence[SourceText], second: Sequence[SourceText]) -> list[SourceText]:
    """Alternates two ranked lists, so cutting from the bottom keeps both kinds."""
    out: list[SourceText] = []
    for i in range(max(len(first), len(second))):
        out.extend(first[i : i + 1])
        out.extend(second[i : i + 1])
    return out
