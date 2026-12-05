import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import StringConstraints

from app.domain.contracts import AnalysisSummary, KnowledgeDomain, SourceType
from app.models.analysis import (
    AnalysisRunStatus,
    MatchType,
    RequirementPriority,
    RequirementUserStatus,
)
from app.schemas.common import InputSchema, Schema

LongText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class EvidenceLink(Schema):
    evidence_id: uuid.UUID
    label: str


class RequirementOut(Schema):
    id: uuid.UUID
    analysis_run_id: uuid.UUID
    code: str
    description: str
    category: str
    priority: RequirementPriority
    desired_outcome: str | None
    acceptance_criteria: str | None
    open_question: str | None
    confidence: float
    is_inferred: bool
    user_status: RequirementUserStatus
    edited_at: datetime | None
    version: int
    evidence: list[EvidenceLink]
    created_at: datetime


class RequirementUpdate(InputSchema):
    non_nullable = frozenset({"description", "category", "priority", "user_status"})
    description: LongText | None = None
    category: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None
    ) = None
    priority: RequirementPriority | None = None
    user_status: RequirementUserStatus | None = None
    desired_outcome: LongText | None = None
    acceptance_criteria: LongText | None = None
    open_question: LongText | None = None


class FitOut(Schema):
    id: uuid.UUID
    requirement_id: uuid.UUID
    requirement_code: str
    capability_id: uuid.UUID | None
    capability_name: str | None
    match_type: MatchType
    confidence: str
    explanation: str
    gaps: str | None
    needs_confirmation: bool
    evidence_ids: list[uuid.UUID]


class AnalysisRunOut(Schema):
    id: uuid.UUID
    prospect_id: uuid.UUID
    job_id: uuid.UUID | None
    status: AnalysisRunStatus
    provider: str
    is_fake: bool
    model: str
    prompt_versions: dict[str, str]
    input_tokens: int
    output_tokens: int
    token_budget: int
    safe_error_code: str | None
    stats: dict[str, Any]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class AnalysisLatest(Schema):
    """Latest run of any status, plus results of the latest succeeded run (may be older)."""

    run: AnalysisRunOut
    result_run_id: uuid.UUID | None
    profile: dict[str, Any] | None
    summary: AnalysisSummary | None
    fit: list[FitOut]


class EvidenceOut(Schema):
    id: uuid.UUID
    analysis_run_id: uuid.UUID
    prospect_id: uuid.UUID
    domain: KnowledgeDomain
    source_type: SourceType | None
    source_id: uuid.UUID | None
    label: str
    quote: str
    location: dict[str, Any]
    flagged: bool
    created_at: datetime
