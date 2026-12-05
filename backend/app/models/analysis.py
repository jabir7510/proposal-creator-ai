"""AI analysis results (spec section 7, stages 1-4). Every run is kept; the latest succeeded run is
what proposal authoring reads."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.domain.contracts import KnowledgeDomain, SourceType
from app.models.mixins import CreatedAt, Timestamps, UUIDPrimaryKey, enum_column


class AnalysisRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class AnalysisRun(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "analysis_runs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        ForeignKeyConstraint(
            ["workspace_id", "prospect_id"],
            ["prospects.workspace_id", "prospects.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "job_id"],
            ["jobs.workspace_id", "jobs.id"],
            ondelete="SET NULL (job_id)",
        ),
        Index(None, "workspace_id", "prospect_id", "created_at"),
        Index(None, "workspace_id", "job_id"),
        # At most one active run per prospect.
        Index(
            "uq_analysis_runs_one_active",
            "prospect_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    prospect_id: Mapped[uuid.UUID]
    job_id: Mapped[uuid.UUID | None]
    status: Mapped[AnalysisRunStatus] = mapped_column(
        enum_column(AnalysisRunStatus, "analysis_run_status"), default=AnalysisRunStatus.QUEUED
    )
    provider: Mapped[str] = mapped_column(String(40))  # "fake" results prove pipeline only
    model: Mapped[str] = mapped_column(String(120))
    prompt_versions: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    token_budget: Mapped[int] = mapped_column(Integer)
    profile: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)  # stage 1
    summary: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)  # AnalysisSummary
    stats: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)  # counts, repairs
    safe_error_code: Mapped[str | None] = mapped_column(String(80))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Evidence(UUIDPrimaryKey, CreatedAt, Base):
    """A source passage retrieved for one run. Its ID is the only citation a model may use.

    `quote` is a bounded snapshot so citations survive re-indexing or deletion of the source.
    """

    __tablename__ = "evidence"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("analysis_run_id", "chunk_id"),
        ForeignKeyConstraint(
            ["workspace_id", "analysis_run_id"],
            ["analysis_runs.workspace_id", "analysis_runs.id"],
            ondelete="CASCADE",
        ),
        Index(None, "workspace_id", "analysis_run_id", "created_at"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    prospect_id: Mapped[uuid.UUID]  # the run's prospect (catalogue evidence too)
    analysis_run_id: Mapped[uuid.UUID]
    chunk_id: Mapped[uuid.UUID | None]  # None for the lead intake record
    domain: Mapped[KnowledgeDomain] = mapped_column(
        enum_column(KnowledgeDomain, "knowledge_domain")
    )
    source_type: Mapped[SourceType | None] = mapped_column(enum_column(SourceType, "source_type"))
    source_id: Mapped[uuid.UUID | None]
    label: Mapped[str] = mapped_column(String(300))
    quote: Mapped[str] = mapped_column(Text)
    location: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
    score: Mapped[float] = mapped_column(Float, default=0.0)


class RequirementPriority(StrEnum):
    MUST = "must"
    SHOULD = "should"
    COULD = "could"


class RequirementUserStatus(StrEnum):
    PROPOSED = "proposed"  # as generated; not yet reviewed by a person
    ACCEPTED = "accepted"
    EDITED = "edited"
    REJECTED = "rejected"


class Requirement(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "requirements"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("analysis_run_id", "code"),
        ForeignKeyConstraint(
            ["workspace_id", "analysis_run_id"],
            ["analysis_runs.workspace_id", "analysis_runs.id"],
            ondelete="CASCADE",
        ),
        Index(None, "workspace_id", "analysis_run_id", "created_at", "id"),
        Index(None, "workspace_id", "prospect_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    prospect_id: Mapped[uuid.UUID]
    analysis_run_id: Mapped[uuid.UUID]
    code: Mapped[str] = mapped_column(String(20))
    description: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(60))
    priority: Mapped[RequirementPriority] = mapped_column(
        enum_column(RequirementPriority, "requirement_priority")
    )
    desired_outcome: Mapped[str | None] = mapped_column(Text)
    acceptance_criteria: Mapped[str | None] = mapped_column(Text)
    open_question: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float)
    is_inferred: Mapped[bool]
    user_status: Mapped[RequirementUserStatus] = mapped_column(
        enum_column(RequirementUserStatus, "requirement_user_status"),
        default=RequirementUserStatus.PROPOSED,
    )
    edited_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, default=1)

    evidence_links: Mapped[list["RequirementEvidence"]] = relationship(
        lazy="raise", cascade="all, delete-orphan", order_by="RequirementEvidence.position"
    )

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012 (SQLAlchemy convention)


class RequirementEvidence(Base):
    __tablename__ = "requirement_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "requirement_id"],
            ["requirements.workspace_id", "requirements.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "evidence_id"],
            ["evidence.workspace_id", "evidence.id"],
            ondelete="CASCADE",
        ),
        Index(None, "workspace_id", "evidence_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    requirement_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    evidence_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    evidence: Mapped[Evidence] = relationship(lazy="raise", viewonly=True)


class MatchType(StrEnum):
    EXISTING_PRODUCT = "existing_product"
    CONFIGURABLE_EXTENSION = "configurable_extension"
    CUSTOM_DEVELOPMENT = "custom_development"
    CONSULTING_SERVICE = "consulting_service"
    THIRD_PARTY_DEPENDENCY = "third_party_dependency"
    NOT_CURRENTLY_SUPPORTED = "not_currently_supported"


class CapabilityFit(UUIDPrimaryKey, CreatedAt, Base):
    """Stage 3: one requirement compared with approved capabilities only."""

    __tablename__ = "capability_fits"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("analysis_run_id", "requirement_id"),
        ForeignKeyConstraint(
            ["workspace_id", "analysis_run_id"],
            ["analysis_runs.workspace_id", "analysis_runs.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "requirement_id"],
            ["requirements.workspace_id", "requirements.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "capability_id"],
            ["capabilities.workspace_id", "capabilities.id"],
            ondelete="SET NULL (capability_id)",
        ),
        Index(None, "workspace_id", "requirement_id"),
        Index(None, "workspace_id", "capability_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    analysis_run_id: Mapped[uuid.UUID]
    requirement_id: Mapped[uuid.UUID]
    capability_id: Mapped[uuid.UUID | None]
    capability_name: Mapped[str | None] = mapped_column(String(200))  # snapshot
    match_type: Mapped[MatchType] = mapped_column(enum_column(MatchType, "match_type"))
    confidence: Mapped[str] = mapped_column(String(10))  # high | medium | low
    explanation: Mapped[str] = mapped_column(Text)
    gaps: Mapped[str | None] = mapped_column(Text)
    needs_confirmation: Mapped[bool]
    evidence_ids: Mapped[list[str]] = mapped_column(JSONB, default=list)  # validated subset


class AIUsageRecord(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "ai_usage_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "analysis_run_id"],
            ["analysis_runs.workspace_id", "analysis_runs.id"],
            ondelete="CASCADE",
        ),
        Index(None, "workspace_id", "created_at"),
        Index(None, "workspace_id", "analysis_run_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    analysis_run_id: Mapped[uuid.UUID | None]
    task: Mapped[str] = mapped_column(String(80))
    prompt_version: Mapped[str] = mapped_column(String(40))
    provider: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(120))
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
