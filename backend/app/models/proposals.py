"""Proposal aggregate shared by authoring/rendering (phase 7) and approval/email (phase 8)."""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import CreatedAt, Timestamps, UUIDPrimaryKey, enum_column


class ProposalStatus(StrEnum):
    DRAFT = "draft"
    APPROVAL_PENDING = "approval_pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    SENT = "sent"
    ARCHIVED = "archived"


class Proposal(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "proposals"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        ForeignKeyConstraint(
            ["workspace_id", "prospect_id"],
            ["prospects.workspace_id", "prospects.id"],
            ondelete="CASCADE",
        ),
        Index(None, "workspace_id", "prospect_id", "created_at"),
        Index(None, "workspace_id", "status", "created_at"),
    )

    workspace_id: Mapped[uuid.UUID]
    prospect_id: Mapped[uuid.UUID]
    title: Mapped[str] = mapped_column(String(200))
    status: Mapped[ProposalStatus] = mapped_column(
        enum_column(ProposalStatus, "proposal_status"), default=ProposalStatus.DRAFT
    )
    current_revision_number: Mapped[int] = mapped_column(Integer, default=0)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    template_version: Mapped[str] = mapped_column(String(40), default="ainsurtech-proposal-v1")
    version: Mapped[int] = mapped_column(Integer, default=1)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012 (SQLAlchemy convention)


class ProposalRevision(UUIDPrimaryKey, CreatedAt, Base):
    """Immutable snapshot. A database trigger rejects UPDATE and DELETE (see migration).

    `content` is a validated `ProposalContent` (app/domain/contracts.py); `content_hash` is the
    SHA-256 of its canonical JSON. Any edit creates a new revision.
    """

    __tablename__ = "proposal_revisions"
    __table_args__ = (
        UniqueConstraint("proposal_id", "number"),
        UniqueConstraint("workspace_id", "id"),
        ForeignKeyConstraint(
            ["workspace_id", "proposal_id"],
            ["proposals.workspace_id", "proposals.id"],
            ondelete="CASCADE",
        ),
    )

    workspace_id: Mapped[uuid.UUID]
    proposal_id: Mapped[uuid.UUID]
    number: Mapped[int] = mapped_column(Integer)
    content: Mapped[dict[str, object]] = mapped_column(JSONB)
    content_hash: Mapped[str] = mapped_column(String(64))
    content_schema_version: Mapped[int] = mapped_column(Integer, default=1)
    analysis_run_id: Mapped[uuid.UUID | None]
    estimator_version: Mapped[str | None] = mapped_column(String(40))
    rate_card_version: Mapped[str | None] = mapped_column(String(80))
    currency: Mapped[str | None] = mapped_column(String(3))
    total_base: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    change_summary: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class ArtifactKind(StrEnum):
    PPTX = "pptx"
    PDF = "pdf"
    PREVIEW_PNG = "preview_png"


class ProposalArtifact(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "proposal_artifacts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "revision_id"],
            ["proposal_revisions.workspace_id", "proposal_revisions.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("revision_id", "kind", "page"),
        Index(None, "revision_id"),
    )

    workspace_id: Mapped[uuid.UUID]
    revision_id: Mapped[uuid.UUID]
    kind: Mapped[ArtifactKind] = mapped_column(enum_column(ArtifactKind, "artifact_kind"))
    page: Mapped[int] = mapped_column(Integer, default=0)  # preview page number; 0 otherwise
    object_key: Mapped[str] = mapped_column(String(1024))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    template_version: Mapped[str] = mapped_column(String(40))
    renderer_version: Mapped[str] = mapped_column(String(40))
    slide_count: Mapped[int | None] = mapped_column(Integer)


class ApprovalDecision(StrEnum):
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"
    INVALIDATED = "invalidated"


class ApprovalEvent(UUIDPrimaryKey, CreatedAt, Base):
    """Append-only (trigger). An approval binds the exact revision, artefact and email content."""

    __tablename__ = "approval_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "revision_id"],
            ["proposal_revisions.workspace_id", "proposal_revisions.id"],
            ondelete="CASCADE",
        ),
        Index(None, "revision_id", "created_at"),
    )

    workspace_id: Mapped[uuid.UUID]
    proposal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("proposals.id", ondelete="CASCADE"))
    revision_id: Mapped[uuid.UUID]
    decision: Mapped[ApprovalDecision] = mapped_column(
        enum_column(ApprovalDecision, "approval_decision")
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    revision_hash: Mapped[str] = mapped_column(String(64))
    artifact_sha256: Mapped[str | None] = mapped_column(String(64))
    recipient_email: Mapped[str | None] = mapped_column(String(320))
    subject: Mapped[str | None] = mapped_column(String(300))
    body_sha256: Mapped[str | None] = mapped_column(String(64))
    comment: Mapped[str | None] = mapped_column(Text)


class EmailDeliveryStatus(StrEnum):
    DRAFT = "draft"
    APPROVAL_PENDING = "approval_pending"
    APPROVED = "approved"
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"
    CANCELLED = "cancelled"


class EmailDelivery(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "email_deliveries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "revision_id"],
            ["proposal_revisions.workspace_id", "proposal_revisions.id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("workspace_id", "idempotency_key"),
        Index(None, "proposal_id", "created_at"),
    )

    workspace_id: Mapped[uuid.UUID]
    proposal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("proposals.id", ondelete="RESTRICT"))
    revision_id: Mapped[uuid.UUID]
    approval_event_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("approval_events.id", ondelete="RESTRICT")
    )
    status: Mapped[EmailDeliveryStatus] = mapped_column(
        enum_column(EmailDeliveryStatus, "email_delivery_status"),
        default=EmailDeliveryStatus.DRAFT,
    )
    recipient_email: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text)
    body_sha256: Mapped[str] = mapped_column(String(64))
    artifact_sha256: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    provider_message_id: Mapped[str | None] = mapped_column(String(300))
    safe_error_code: Mapped[str | None] = mapped_column(String(80))
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
