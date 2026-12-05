"""Pure helpers that fit the analysis stages into a per-request token limit."""

from typing import Any

import pytest

from app.providers.ai.base import SourceText, estimate_tokens
from app.services import analysis_capped as capped


def source(i: int, words: int = 100) -> SourceText:
    return SourceText(ref=f"r{i}", label="doc", text="claim " * words)


def requirement(i: int, text: str = "", **kw: Any) -> dict[str, Any]:
    return {
        "code": f"REQ-{i:03d}",
        "description": text or f"Requirement number {i} " + "detail " * 200,
        "category": "claims",
        "priority": "must" if i % 3 == 0 else "could",
        "is_inferred": False,
        "evidence_ids": [f"r{i}"],
        "confidence": 0.5,
        **kw,
    }


def test_lowest_ranked_sources_are_dropped_first() -> None:
    sources = [source(i) for i in range(5)]
    cost = capped.source_cost(sources[0])
    kept, dropped = capped.fit_sources(sources, used=10, limit=10 + 2 * cost + 1)
    assert [s.ref for s in kept] == ["r0", "r1"] and dropped == 3


def test_packing_splits_into_bounded_batches_and_counts_the_rest() -> None:
    sources = [source(i) for i in range(10)] + [source(99, words=100_000)]
    cost = capped.source_cost(sources[0])
    batches, dropped = capped.pack_sources(sources, used=50, limit=50 + 3 * cost + 2, max_batches=3)
    assert [len(b) for b in batches] == [3, 3, 3]
    assert dropped == 2  # one over the batch limit, one too large on its own
    assert [s.ref for b in batches for s in b] == [f"r{i}" for i in range(9)]


def test_merging_removes_duplicates_and_keeps_every_batch() -> None:
    first = [requirement(1, "The system MUST support claims.", is_inferred=True)]
    second = [
        requirement(2, "the system must support claims", confidence=0.9),
        requirement(3, "Reporting is needed"),
    ]
    merged = capped.merge_requirements([first, second])
    assert [r["description"] for r in merged] == [
        "The system MUST support claims.",
        "Reporting is needed",
    ]
    assert merged[0]["evidence_ids"] == ["r1", "r2"]
    assert (merged[0]["is_inferred"], merged[0]["confidence"]) == (False, 0.9)
    assert capped.merge_requirements([]) == []
    many = [[requirement(i, f"unique {i}") for i in range(30)] for _ in range(2)]
    many[1] = [requirement(i, f"other {i}") for i in range(30)]
    assert len(capped.merge_requirements(many)) == capped.MAX_REQUIREMENTS


@pytest.mark.parametrize("limit", [5000, 1200, 400])
def test_solution_context_is_shortened_until_it_fits(limit: int) -> None:
    requirements = [requirement(i) for i in range(1, 31)]
    fits = [
        {
            "requirement_code": r["code"],
            "capability_name": "Claims platform",
            "match_type": "existing_product",
            "needs_confirmation": False,
            "explanation": "not sent",
        }
        for r in requirements
    ]
    context = capped.solution_context({"company_name": "N"}, requirements, fits, limit)
    assert estimate_tokens(str(context)) <= limit
    kept = context["requirements"]
    assert kept and len(context["fit"]) == len(kept)
    assert "evidence_ids" not in kept[0] and "explanation" not in context["fit"][0]
    if len(kept) < 30:  # must-haves survive longest
        assert any(r["priority"] == "must" for r in kept)


def test_profile_context_is_bounded() -> None:
    fields = [{"name": f"f{i}", "value": "x" * 2000} for i in range(25)]
    profile = capped.compact_profile(fields, ["y" * 600] * 15, 900)
    assert estimate_tokens(str(profile)) <= 900


def test_interleave_alternates() -> None:
    refs = [s.ref for s in capped.interleave([source(1), source(2), source(3)], [source(9)])]
    assert refs == ["r1", "r9", "r2", "r3"]
