import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    DateTime,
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
from app.models.mixins import Timestamps, UUIDPrimaryKey, enum_column


class ProspectStatus(StrEnum):
    NEW = "new"
    QUALIFIED = "qualified"
    IN_ANALYSIS = "in_analysis"
    ANALYSIS_READY = "analysis_ready"
    PROPOSAL_IN_PROGRESS = "proposal_in_progress"
    PROPOSAL_SENT = "proposal_sent"
    CLOSED_WON = "closed_won"
    CLOSED_LOST = "closed_lost"
    ARCHIVED = "archived"


MANUAL_STATUSES = frozenset(
    {
        ProspectStatus.NEW,
        ProspectStatus.QUALIFIED,
        ProspectStatus.CLOSED_WON,
        ProspectStatus.CLOSED_LOST,
        ProspectStatus.ARCHIVED,
    }
)


class LeadSource(StrEnum):
    MANUAL = "manual"
    CHATBOT = "chatbot"


class ConsentStatus(StrEnum):
    UNKNOWN = "unknown"
    GRANTED = "granted"
    DENIED = "denied"


class Prospect(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "prospects"
    __table_args__ = (
        # Target for composite foreign keys: children cannot point across workspaces.
        UniqueConstraint("workspace_id", "id"),
        Index(None, "workspace_id", "status", "created_at"),
        Index(None, "workspace_id", "created_at", "id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    company_name: Mapped[str] = mapped_column(String(200))
    website: Mapped[str | None] = mapped_column(String(2048))
    industry: Mapped[str | None] = mapped_column(String(120))
    region: Mapped[str | None] = mapped_column(String(120))
    lead_source: Mapped[LeadSource] = mapped_column(enum_column(LeadSource, "lead_source"))
    status: Mapped[ProspectStatus] = mapped_column(
        enum_column(ProspectStatus, "prospect_status"),
        default=ProspectStatus.NEW,
    )
    problem_statement: Mapped[str | None] = mapped_column(Text)
    consent_status: Mapped[ConsentStatus] = mapped_column(
        enum_column(ConsentStatus, "consent_status"),
        default=ConsentStatus.UNKNOWN,
    )
    consent_source: Mapped[str | None] = mapped_column(String(200))
    consent_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1)

    contacts: Mapped[list["ProspectContact"]] = relationship(
        back_populates="prospect",
        order_by="ProspectContact.created_at",
        cascade="all, delete-orphan",
        lazy="raise",
        overlaps="prospect",
    )

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012 (SQLAlchemy convention)


class ProspectContact(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "prospect_contacts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "prospect_id"],
            ["prospects.workspace_id", "prospects.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("prospect_id", "normalized_email"),  # also serves prospect_id lookups
        Index(
            "uq_prospect_contacts_one_primary",
            "prospect_id",
            unique=True,
            postgresql_where=text("is_primary"),
        ),
    )

    workspace_id: Mapped[uuid.UUID]
    prospect_id: Mapped[uuid.UUID]
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(320))
    normalized_email: Mapped[str] = mapped_column(String(320))
    title: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(50))
    is_primary: Mapped[bool] = mapped_column(default=False)

    prospect: Mapped[Prospect] = relationship(back_populates="contacts", overlaps="contacts")


class ConversationStatus(StrEnum):
    OPEN = "open"
    COMPLETED = "completed"
    DECLINED = "declined"
    EXPIRED = "expired"


class LeadConversation(UUIDPrimaryKey, Timestamps, Base):
    """Chat intake state. Only structured answers are stored, never a free transcript."""

    __tablename__ = "lead_conversations"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    prospect_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("prospects.id", ondelete="SET NULL")
    )
    token_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[ConversationStatus] = mapped_column(
        enum_column(ConversationStatus, "conversation_status"),
        default=ConversationStatus.OPEN,
    )
    step: Mapped[int] = mapped_column(Integer, default=0)
    answers: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
