"""Knowledge base: reviewed provider capabilities, indexed chunks and the embedding cache.

Chunks are the system of record for retrievable text; Milvus holds only their vectors and
filter fields. A search hit is always re-read from `knowledge_chunks` with the caller's scope.
"""

import uuid
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.domain.contracts import KnowledgeDomain, SourceType
from app.models.mixins import CreatedAt, Timestamps, UUIDPrimaryKey, enum_column


class CapabilityStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    REJECTED = "rejected"


class CapabilityKind(StrEnum):
    PRODUCT = "product"
    SERVICE = "service"
    TECHNOLOGY = "technology"
    SEGMENT = "segment"


class Capability(UUIDPrimaryKey, Timestamps, Base):
    """A provider product/service record. Only `approved` records reach client-facing analysis."""

    __tablename__ = "capabilities"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "key"),
        Index(None, "workspace_id", "created_at", "id"),
        Index(None, "workspace_id", "status", "created_at", "id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(80))  # stable slug, e.g. "icor"
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[CapabilityKind] = mapped_column(enum_column(CapabilityKind, "capability_kind"))
    category: Mapped[str] = mapped_column(String(120))
    summary: Mapped[str] = mapped_column(Text)  # short reviewed description
    use_cases: Mapped[list[str]] = mapped_column(JSONB, default=list)
    industries: Mapped[list[str]] = mapped_column(JSONB, default=list)
    prerequisites: Mapped[list[str]] = mapped_column(JSONB, default=list)
    integration_needs: Mapped[list[str]] = mapped_column(JSONB, default=list)
    exclusions: Mapped[list[str]] = mapped_column(JSONB, default=list)
    source_urls: Mapped[list[str]] = mapped_column(JSONB, default=list)
    evidence_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[CapabilityStatus] = mapped_column(
        enum_column(CapabilityStatus, "capability_status"), default=CapabilityStatus.DRAFT
    )
    review_note: Mapped[str | None] = mapped_column(String(1000))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # Content revision: bumped on every content edit; indexing replaces older revisions.
    revision: Mapped[int] = mapped_column(Integer, default=1)
    version: Mapped[int] = mapped_column(Integer, default=1)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012 (SQLAlchemy convention)


class KnowledgeChunk(UUIDPrimaryKey, CreatedAt, Base):
    """One retrievable passage. The ID equals the Milvus primary key."""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "source_id", "source_revision", "chunk_index"),
        ForeignKeyConstraint(
            ["workspace_id", "prospect_id"],
            ["prospects.workspace_id", "prospects.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "(domain = 'prospect' AND prospect_id IS NOT NULL) OR "
            "(domain = 'provider_catalog' AND prospect_id IS NULL)",
            name="domain_scope",
        ),
        Index(None, "workspace_id", "prospect_id", "created_at"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    prospect_id: Mapped[uuid.UUID | None]
    domain: Mapped[KnowledgeDomain] = mapped_column(
        enum_column(KnowledgeDomain, "knowledge_domain")
    )
    source_type: Mapped[SourceType] = mapped_column(enum_column(SourceType, "source_type"))
    source_id: Mapped[uuid.UUID]
    source_revision: Mapped[int] = mapped_column(Integer)
    chunk_index: Mapped[int] = mapped_column(Integer)
    title: Mapped[str | None] = mapped_column(String(300))
    text: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer)
    text_hash: Mapped[str] = mapped_column(String(64))
    location: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)


class EmbeddingCacheEntry(Base):
    """Vectors keyed by (model, dimensions, kind, normalised text hash). Holds no text."""

    __tablename__ = "embedding_cache"

    model: Mapped[str] = mapped_column(String(120), primary_key=True)
    dimensions: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)  # query | document
    text_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    vector: Mapped[bytes] = mapped_column(LargeBinary)  # little-endian float32
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
