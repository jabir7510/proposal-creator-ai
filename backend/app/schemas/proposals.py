import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.domain.contracts import ProposalContent
from app.models.proposals import ArtifactKind, ProposalStatus
from app.schemas.common import InputSchema, Schema

Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
MAX_ITEMS = 30


class ProposalCreate(InputSchema):
    title: Title | None = None


class EvidenceRefIn(InputSchema):
    evidence_id: uuid.UUID
    # Ignored on save: labels are restored from the proposal's source records.
    label: Annotated[str, StringConstraints(max_length=200)] = ""


class ClaimIn(InputSchema):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1500)]
    basis: Literal["evidence", "assumption", "recommendation"]
    evidence: list[EvidenceRefIn] = Field(default_factory=list, max_length=10)


class FitRowIn(InputSchema):
    requirement: Line
    capability: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None
    match_type: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)
    ]
    confidence: Literal["high", "medium", "low"]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=600)] = ""
    needs_confirmation: bool = False


Claims = Annotated[list[ClaimIn], Field(max_length=MAX_ITEMS)]
Lines = Annotated[list[Line], Field(max_length=MAX_ITEMS)]


class ProposalDraftEdit(InputSchema):
    """Wording edits. Omitted sections are unchanged. Dates, revision number, the demo label and
    the estimate (including all money fields) are not accepted: they come from the application
    and the estimator only."""

    non_nullable: ClassVar[frozenset[str]] = frozenset(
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

    title: Title | None = None
    executive_summary: Claims | None = None
    understanding: Claims | None = None
    pain_points: Claims | None = None
    objectives: Claims | None = None
    success_metrics: Lines | None = None
    solution_overview: Claims | None = None
    fit_matrix: Annotated[list[FitRowIn], Field(max_length=60)] | None = None
    architecture_components: Lines | None = None
    integrations: Lines | None = None
    in_scope: Lines | None = None
    out_of_scope: Lines | None = None
    deliverables: Lines | None = None
    risks: Lines | None = None
    assumptions: Lines | None = None
    dependencies: Lines | None = None
    open_questions: Lines | None = None
    next_steps: Lines | None = None
    change_summary: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None
    ) = None


class ProposalOut(Schema):
    id: uuid.UUID
    prospect_id: uuid.UUID
    title: str
    status: ProposalStatus
    current_revision_number: int
    template_version: str
    owner_id: uuid.UUID | None
    version: int
    created_at: datetime
    updated_at: datetime


class RevisionSummary(Schema):
    id: uuid.UUID
    number: int
    content_hash: str
    change_summary: str | None
    analysis_run_id: uuid.UUID | None
    estimator_version: str | None
    currency: str | None
    total_base: Decimal | None
    created_by: uuid.UUID | None
    created_at: datetime


class RevisionDetail(RevisionSummary):
    content: ProposalContent


class ProposalDetail(ProposalOut):
    current_revision: RevisionDetail


class RenderRequest(InputSchema):
    revision_number: Annotated[int, Field(ge=1)] | None = None


class ArtifactOut(Schema):
    id: uuid.UUID
    kind: ArtifactKind
    page: int
    sha256: str
    size_bytes: int
    template_version: str
    renderer_version: str
    slide_count: int | None
    created_at: datetime
    url: str  # presigned, short-lived; never stored


class ArtifactSet(BaseModel):
    revision_id: uuid.UUID
    revision_number: int
    content_hash: str
    pptx: ArtifactOut | None
    pdf: ArtifactOut | None
    previews: list[ArtifactOut]
    warnings: list[str]
    url_expires_in_seconds: int
