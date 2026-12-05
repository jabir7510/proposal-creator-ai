"""Uploaded prospect documents (phase 2). State changes go through `services.document_state`."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import Timestamps, UUIDPrimaryKey, enum_column


class DocumentStatus(StrEnum):
    PENDING_UPLOAD = "pending_upload"
    UPLOADED = "uploaded"
    VALIDATING = "validating"
    REJECTED = "rejected"
    EXTRACTING = "extracting"
    EXTRACTED = "extracted"
    OCR_REQUIRED = "ocr_required"
    FAILED = "failed"


TERMINAL_DOCUMENT_STATUSES = frozenset(
    {
        DocumentStatus.REJECTED,
        DocumentStatus.EXTRACTED,
        DocumentStatus.OCR_REQUIRED,
        DocumentStatus.FAILED,
    }
)


class Document(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        ForeignKeyConstraint(
            ["workspace_id", "prospect_id"],
            ["prospects.workspace_id", "prospects.id"],
            ondelete="CASCADE",
        ),
        # List endpoint (newest first) and the composite prospect foreign key.
        Index(None, "workspace_id", "prospect_id", "created_at", "id"),
        # Checksum dedupe per prospect; rejected/failed/deleted rows never block a re-upload.
        Index(
            "uq_documents_prospect_sha256",
            "workspace_id",
            "prospect_id",
            "sha256",
            unique=True,
            postgresql_where=text(
                "deleted_at IS NULL AND sha256 IS NOT NULL AND status NOT IN ('rejected', 'failed')"
            ),
        ),
        Index(None, "uploaded_by"),
    )

    workspace_id: Mapped[uuid.UUID]
    prospect_id: Mapped[uuid.UUID]
    original_filename: Mapped[str] = mapped_column(String(255))  # display only
    extension: Mapped[str] = mapped_column(String(10))
    content_type: Mapped[str] = mapped_column(String(120))  # server-chosen from the extension
    declared_size: Mapped[int] = mapped_column(BigInteger)
    byte_size: Mapped[int | None] = mapped_column(BigInteger)  # verified by HEAD on completion
    sha256: Mapped[str | None] = mapped_column(String(64))
    object_key: Mapped[str] = mapped_column(String(1024))  # server-generated, never client input
    status: Mapped[DocumentStatus] = mapped_column(
        enum_column(DocumentStatus, "document_status"), default=DocumentStatus.PENDING_UPLOAD
    )
    reject_reason: Mapped[str | None] = mapped_column(String(60))  # safe code shown to users
    revision: Mapped[int] = mapped_column(Integer, default=1)
    parser_version: Mapped[str | None] = mapped_column(String(40))
    extracted_object_key: Mapped[str | None] = mapped_column(String(1024))
    extraction_status: Mapped[str | None] = mapped_column(String(20))
    coverage: Mapped[float | None] = mapped_column(Float)
    unit_count: Mapped[int | None] = mapped_column(Integer)  # pages, sheets or slides
    block_count: Mapped[int | None] = mapped_column(Integer)
    warning_count: Mapped[int] = mapped_column(Integer, default=0)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    last_job_id: Mapped[uuid.UUID | None]
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
