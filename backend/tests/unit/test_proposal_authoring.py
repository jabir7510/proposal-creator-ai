"""Proposal content authoring: pending sections, dates, canonical hash, edit rules."""

import json
import uuid
from datetime import date

import pytest

from app.proposals import authoring
from app.proposals.authoring import ContentEditError, apply_edit, content_hash
from tests.proposal_samples import EV, content


def test_missing_inputs_give_pending_sections_not_invented_content() -> None:
    c = content(with_estimate=False, with_summary=False)
    assert c.estimate is None
    assert c.executive_summary[0].text == authoring.ANALYSIS_PENDING
    assert all(claim.basis == "assumption" for claim in c.understanding)
    assert c.understanding[0].text.startswith("As stated at intake:")
    assert c.in_scope == (authoring.SCOPE_PENDING,)
    assert c.fit_matrix == () and c.references == ()


def test_dates_come_from_the_application() -> None:
    c = content()
    assert (c.proposal_date, c.valid_until) == ("2026-12-05", "2027-01-04")
    assert c.demo_label.startswith("Demonstration proposal")
    assert c.revision_number == 1


def test_content_hash_is_canonical_and_deterministic() -> None:
    a, b = content(), content()
    assert content_hash(a) == content_hash(b)
    assert len(content_hash(a)) == 64
    canonical = authoring.canonical_json(a)
    assert canonical == json.dumps(
        json.loads(canonical), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    changed = a.model_copy(update={"title": "Another title"})
    assert content_hash(changed) != content_hash(a)


def test_edit_changes_wording_and_sets_revision() -> None:
    c = content()
    edited = apply_edit(
        c, {"executive_summary": [{"text": "New wording", "basis": "recommendation"}]}, 2
    )
    assert edited.revision_number == 2
    assert edited.executive_summary[0].text == "New wording"
    assert edited.estimate == c.estimate  # untouched
    assert c.executive_summary[0].text != "New wording"  # the original is immutable


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"estimate": None}, "estimate"),
        ({"proposal_date": "2030-01-01"}, "proposal_date"),
        ({"demo_label": ""}, "demo_label"),
        ({"references": []}, "references"),
        ({"executive_summary": []}, "executive_summary"),
        ({"title": ""}, "title"),
        ({"understanding": [{"text": "x", "basis": "evidence"}]}, "understanding"),
        ({"objectives": [{"text": "x", "basis": "guess"}]}, "objectives.0.basis"),
    ],
)
def test_forbidden_or_invalid_edits(changes: dict[str, object], field: str) -> None:
    with pytest.raises(ContentEditError) as err:
        apply_edit(content(), changes, 2)
    assert err.value.field == field


def test_claims_may_cite_only_known_sources_with_canonical_labels() -> None:
    c = content()
    foreign = {"evidence_id": str(uuid.uuid4()), "label": "made up"}
    with pytest.raises(ContentEditError):
        apply_edit(
            c, {"pain_points": [{"text": "x", "basis": "evidence", "evidence": [foreign]}]}, 2
        )
    relabel = {"evidence_id": str(EV[0]), "label": "renamed by user"}
    edited = apply_edit(
        c, {"pain_points": [{"text": "x", "basis": "evidence", "evidence": [relabel]}]}, 2
    )
    assert edited.pain_points[0].evidence[0].label == "RFP.pdf p.1"


def test_title_defaults_and_is_bounded() -> None:
    assert authoring.default_title("Acme") == "Solution proposal for Acme"
    long = authoring.build_content(
        prospect=authoring.ProspectFacts("Acme", None, None, None),
        summary=None,
        estimate=None,
        title="x" * 500,
        today=date(2026, 1, 1),
        validity_days=10,
        revision_number=1,
        contact_name=None,
        contact_email=None,
    )
    assert len(long.title) == authoring.MAX_TITLE
    assert long.valid_until == "2026-01-11"
