"""Estimation (phase 6): role catalogue, versioned rate cards, phase templates, estimates.

Money and effort are NUMERIC. Child tables use composite (workspace_id, id) foreign keys so a row
can never point into another workspace.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.domain.contracts import Seniority, WorkCategory
from app.models.mixins import Timestamps, UUIDPrimaryKey, enum_column


class RateCardStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    RETIRED = "retired"


class EstimateState(StrEnum):
    CURRENT = "current"  # the latest version; editable
    SUPERSEDED = "superseded"  # frozen by a later draft or recalculation


class DiscountKind(StrEnum):
    PERCENT = "percent"
    AMOUNT = "amount"


class EstimationRole(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "estimation_roles"
    __table_args__ = (
        UniqueConstraint("workspace_id", "role_key"),
        UniqueConstraint("workspace_id", "id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    role_key: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120))
    responsibility: Mapped[str] = mapped_column(String(500), default="")
    default_seniority: Mapped[Seniority] = mapped_column(enum_column(Seniority, "seniority"))
    experience_band: Mapped[str] = mapped_column(String(80), default="")
    default_allocation: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal(1))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class PhaseTemplate(UUIDPrimaryKey, Timestamps, Base):
    """Spec 8.2 phases. `default_tasks` (WbsTask dicts) seed a WBS when there are no
    requirements; they hold effort bounds only, never rates or dates."""

    __tablename__ = "estimation_phase_templates"
    __table_args__ = (
        UniqueConstraint("workspace_id", "phase_key"),
        UniqueConstraint("workspace_id", "id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    phase_key: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(500), default="")
    sort_order: Mapped[int] = mapped_column(Integer)
    depends_on: Mapped[list[str]] = mapped_column(JSONB, default=list)
    default_tasks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)


class RateCard(UUIDPrimaryKey, Timestamps, Base):
    """One version of a named rate card. Approved and retired cards are immutable."""

    __tablename__ = "rate_cards"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "name", "version_number"),
        # At most one approved card per workspace: approving another retires it.
        Index(
            "uq_rate_cards_one_approved",
            "workspace_id",
            unique=True,
            postgresql_where=text("status = 'approved'"),
        ),
        Index(None, "workspace_id", "created_at", "id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    version_number: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[RateCardStatus] = mapped_column(
        enum_column(RateCardStatus, "rate_card_status"), default=RateCardStatus.DRAFT
    )
    currency: Mapped[str] = mapped_column(String(3))
    effective_from: Mapped[date] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(String(1000), default="")
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, default=1)

    lines: Mapped[list["RateCardLine"]] = relationship(
        order_by="(RateCardLine.role_key, RateCardLine.seniority)",
        cascade="all, delete-orphan",
        lazy="raise",
    )

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012 (SQLAlchemy convention)

    @property
    def version_label(self) -> str:
        return f"{self.name} v{self.version_number}"


class RateCardLine(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "rate_card_lines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "rate_card_id"],
            ["rate_cards.workspace_id", "rate_cards.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "role_key"],
            ["estimation_roles.workspace_id", "estimation_roles.role_key"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("rate_card_id", "role_key", "seniority"),  # serves rate_card_id lookups
        Index(None, "workspace_id", "role_key"),
    )

    workspace_id: Mapped[uuid.UUID]
    rate_card_id: Mapped[uuid.UUID]
    role_key: Mapped[str] = mapped_column(String(60))
    seniority: Mapped[Seniority] = mapped_column(enum_column(Seniority, "seniority"))
    hourly_rate: Mapped[Decimal] = mapped_column(Numeric(14, 2))


class Estimate(UUIDPrimaryKey, Timestamps, Base):
    """One estimate version for a prospect. Only the CURRENT version is editable; every edit
    recalculates `result` in the same transaction with the version's pinned rate card.
    Recalculation creates the next version and re-resolves the approved rate card."""

    __tablename__ = "estimates"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("prospect_id", "version_number"),
        UniqueConstraint("source_job_id"),  # a retried draft job never creates two versions
        ForeignKeyConstraint(
            ["workspace_id", "prospect_id"],
            ["prospects.workspace_id", "prospects.id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "rate_card_id"],
            ["rate_cards.workspace_id", "rate_cards.id"],
            ondelete="RESTRICT",
        ),
        Index(None, "workspace_id", "prospect_id", "created_at", "id"),
        Index(
            "uq_estimates_one_current",
            "prospect_id",
            unique=True,
            postgresql_where=text("state = 'current'"),
        ),
        Index(None, "workspace_id", "rate_card_id"),
    )

    workspace_id: Mapped[uuid.UUID]
    prospect_id: Mapped[uuid.UUID]
    version_number: Mapped[int] = mapped_column(Integer)
    state: Mapped[EstimateState] = mapped_column(
        enum_column(EstimateState, "estimate_state"), default=EstimateState.CURRENT
    )
    source: Mapped[str] = mapped_column(String(20))  # ai | template | manual
    analysis_run_id: Mapped[uuid.UUID | None]
    source_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL")
    )
    start_date: Mapped[date] = mapped_column(Date)
    allocation: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict)  # pool -> headcount
    assumptions: Mapped[list[str]] = mapped_column(JSONB, default=list)
    exclusions: Mapped[list[str]] = mapped_column(JSONB, default=list)
    rate_card_id: Mapped[uuid.UUID | None]
    rate_card_version: Mapped[str | None] = mapped_column(String(140))
    estimator_version: Mapped[str] = mapped_column(String(40))
    pricing_status: Mapped[str] = mapped_column(String(40))
    currency: Mapped[str] = mapped_column(String(3))
    total_base: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    input_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1)

    tasks: Mapped[list["EstimateTask"]] = relationship(
        order_by="EstimateTask.position", cascade="all, delete-orphan", lazy="raise"
    )
    third_party_costs: Mapped[list["EstimateThirdPartyCost"]] = relationship(
        order_by="EstimateThirdPartyCost.created_at", cascade="all, delete-orphan", lazy="raise"
    )
    discounts: Mapped[list["EstimateDiscount"]] = relationship(
        order_by="EstimateDiscount.created_at", cascade="all, delete-orphan", lazy="raise"
    )

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012 (SQLAlchemy convention)


class EstimateTask(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "estimate_tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "estimate_id"],
            ["estimates.workspace_id", "estimates.id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("estimate_id", "code"),  # serves estimate_id lookups
    )

    workspace_id: Mapped[uuid.UUID]
    estimate_id: Mapped[uuid.UUID]
    position: Mapped[int] = mapped_column(Integer)
    code: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    deliverable: Mapped[str] = mapped_column(String(500), default="")
    acceptance_criteria: Mapped[str] = mapped_column(String(1000), default="")
    phase: Mapped[str] = mapped_column(String(60))
    category: Mapped[WorkCategory] = mapped_column(enum_column(WorkCategory, "work_category"))
    role_key: Mapped[str] = mapped_column(String(60))
    seniority: Mapped[Seniority] = mapped_column(enum_column(Seniority, "seniority"))
    effort_low_hours: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    effort_likely_hours: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    effort_high_hours: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    depends_on: Mapped[list[str]] = mapped_column(JSONB, default=list)
    requirement_codes: Mapped[list[str]] = mapped_column(JSONB, default=list)
    uncertainty: Mapped[str] = mapped_column(String(10), default="medium")
    rationale: Mapped[str] = mapped_column(String(1000), default="")


class EstimateThirdPartyCost(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "estimate_third_party_costs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "estimate_id"],
            ["estimates.workspace_id", "estimates.id"],
            ondelete="CASCADE",
        ),
        Index(None, "estimate_id"),
    )

    workspace_id: Mapped[uuid.UUID]
    estimate_id: Mapped[uuid.UUID]
    description: Mapped[str] = mapped_column(String(200))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    recurring: Mapped[bool] = mapped_column(Boolean, default=False)


class EstimateDiscount(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "estimate_discounts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "estimate_id"],
            ["estimates.workspace_id", "estimates.id"],
            ondelete="CASCADE",
        ),
        Index(None, "estimate_id"),
    )

    workspace_id: Mapped[uuid.UUID]
    estimate_id: Mapped[uuid.UUID]
    description: Mapped[str] = mapped_column(String(200))
    kind: Mapped[DiscountKind] = mapped_column(enum_column(DiscountKind, "discount_kind"))
    value: Mapped[Decimal] = mapped_column(Numeric(14, 4))  # fraction for percent, else amount
