"""Proposal content authoring (spec stage 7). Pure functions: no I/O, no AI.

Content is assembled from the validated analysis summary, the deterministic estimate and the
prospect. Missing inputs produce explicit "pending" statements, never invented content. Dates
come from the application clock and configuration, never from a model.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from pydantic import ValidationError

from app.domain.contracts import (
    AnalysisSummary,
    Claim,
    EstimateResult,
    EvidenceRef,
    ProposalContent,
)

ANALYSIS_PENDING = (
    "Analysis pending: the AI analysis of this prospect has not completed, so this section "
    "will be completed after the analysis has run and been reviewed."
)
SOLUTION_PENDING = (
    "Proposed solution pending: AInsurtech will confirm the solution once the prospect "
    "requirements have been analysed and matched to approved capabilities."
)
SCOPE_PENDING = "Scope pending: to be confirmed after analysis and review."
DEFAULT_NEXT_STEPS = (
    "Review this proposal with the AInsurtech team",
    "Confirm scope, open questions and assumptions",
    "Agree the delivery plan and commercial terms",
)
MAX_TITLE = 200

# Sections a user may reword. Everything else (dates, revision, demo label, the estimate and its
# money fields, references) is set only by the application or the estimator.
EDITABLE_SECTIONS = frozenset(
    {
        "title",
        "executive_summary",
        "understanding",
        "pain_points",
        "objectives",
        "success_metrics",
        "solution_overview",
        "fit_matrix",
        "architecture_components",
        "integrations",
        "in_scope",
        "out_of_scope",
        "deliverables",
        "risks",
        "assumptions",
        "dependencies",
        "open_questions",
        "next_steps",
    }
)
REQUIRED_NON_EMPTY = frozenset({"title", "executive_summary", "understanding"})
CLAIM_SECTIONS = (
    "executive_summary",
    "understanding",
    "pain_points",
    "objectives",
    "solution_overview",
)


class ContentEditError(ValueError):
    """An edit that would produce invalid content (mapped to a 422 by the service)."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class ProspectFacts:
    company_name: str
    problem_statement: str | None
    industry: str | None
    region: str | None


def _assumption(text: str) -> Claim:
    return Claim(text=text, basis="assumption")


def default_title(prospect_name: str) -> str:
    return f"Solution proposal for {prospect_name}"[:MAX_TITLE]


def build_content(
    *,
    prospect: ProspectFacts,
    summary: AnalysisSummary | None,
    estimate: EstimateResult | None,
    title: str | None,
    today: date,
    validity_days: int,
    revision_number: int,
    contact_name: str | None,
    contact_email: str | None,
) -> ProposalContent:
    name = prospect.company_name
    intake: list[Claim] = []
    if prospect.problem_statement and prospect.problem_statement.strip():
        intake.append(
            _assumption(f"As stated at intake: {prospect.problem_statement.strip()[:900]}")
        )
    context = ", ".join(v for v in (prospect.industry, prospect.region) if v)
    if context:
        intake.append(_assumption(f"Prospect context recorded at intake: {context}."))

    base: dict[str, Any] = {
        "title": (title or default_title(name)).strip()[:MAX_TITLE],
        "prospect_name": name,
        "proposal_date": today.isoformat(),
        "valid_until": (today + timedelta(days=validity_days)).isoformat(),
        "revision_number": revision_number,
        "estimate": estimate,
        "contact_name": contact_name,
        "contact_email": contact_email,
        "next_steps": DEFAULT_NEXT_STEPS,
    }
    if summary is None:
        base |= {
            "executive_summary": (_assumption(ANALYSIS_PENDING),),
            "understanding": (*intake, _assumption(ANALYSIS_PENDING))
            if intake
            else (_assumption(ANALYSIS_PENDING),),
            "solution_overview": (_assumption(SOLUTION_PENDING),),
            "in_scope": (SCOPE_PENDING,),
        }
        return ProposalContent.model_validate(base)

    data = summary.model_dump(exclude={"schema_version", "analysis_run_id", "prospect_name"})
    base |= data
    if not summary.executive_summary:
        base["executive_summary"] = (_assumption(ANALYSIS_PENDING),)
    if not summary.understanding:
        base["understanding"] = tuple(intake) or (_assumption(ANALYSIS_PENDING),)
    if not summary.solution_overview:
        base["solution_overview"] = (_assumption(SOLUTION_PENDING),)
    if not summary.in_scope:
        base["in_scope"] = (SCOPE_PENDING,)
    return ProposalContent.model_validate(base)


def canonical_json(content: ProposalContent) -> str:
    return json.dumps(
        content.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def content_hash(content: ProposalContent) -> str:
    return hashlib.sha256(canonical_json(content).encode("utf-8")).hexdigest()


def apply_edit(
    current: ProposalContent, changes: dict[str, Any], revision_number: int
) -> ProposalContent:
    """A new content object with edited wording. Only EDITABLE_SECTIONS may change; claims may
    cite only evidence already referenced by the proposal."""
    unknown = sorted(set(changes) - EDITABLE_SECTIONS)
    if unknown:
        raise ContentEditError(unknown[0], f"{unknown[0]} cannot be edited")
    for field in REQUIRED_NON_EMPTY & set(changes):
        if not changes[field]:
            raise ContentEditError(field, f"{field} cannot be empty")
    known = {ref.evidence_id: ref.label for ref in current.references}
    for section in CLAIM_SECTIONS:
        for claim in getattr(current, section):
            for ref in claim.evidence:
                known.setdefault(ref.evidence_id, ref.label)
    data = current.model_dump()
    data.update(changes)
    data["revision_number"] = revision_number
    try:
        updated = ProposalContent.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        field = ".".join(str(p) for p in first["loc"])
        raise ContentEditError(field, first["msg"]) from exc
    canonical: dict[str, Any] = {}
    for section in CLAIM_SECTIONS:
        claims = []
        for claim in getattr(updated, section):
            if claim.basis == "evidence" and not claim.evidence:
                raise ContentEditError(section, "An evidence claim needs at least one source")
            if any(ref.evidence_id not in known for ref in claim.evidence):
                raise ContentEditError(section, "Claims may cite only the proposal's sources")
            # Citation labels always come from the source record, never from the edit.
            evidence = tuple(
                EvidenceRef(evidence_id=ref.evidence_id, label=known[ref.evidence_id])
                for ref in claim.evidence
            )
            claims.append(claim.model_copy(update={"evidence": evidence}))
        canonical[section] = tuple(claims)
    return updated.model_copy(update=canonical)
