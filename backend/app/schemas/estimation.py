import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, ClassVar, Literal

from pydantic import Field, StringConstraints

from app.domain.contracts import EstimateResult, Seniority, WorkCategory
from app.models.estimation import DiscountKind, EstimateState, RateCardStatus
from app.schemas.common import InputSchema, Schema

Currency = Annotated[str, StringConstraints(pattern="^[A-Z]{3}$")]
Code = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,40}$")]
Key = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,60}$")]
Hours = Annotated[Decimal, Field(ge=0, le=5000, max_digits=6, decimal_places=2)]
Rate = Annotated[Decimal, Field(gt=0, le=100_000, max_digits=14, decimal_places=2)]
Money = Annotated[Decimal, Field(ge=0, le=1_000_000_000, max_digits=14, decimal_places=2)]
Note = Annotated[str, StringConstraints(min_length=1, max_length=500)]


# --------------------------------------------------------------------------- roles


class RoleOut(Schema):
    role_key: str
    name: str
    responsibility: str
    default_seniority: Seniority
    experience_band: str
    default_allocation: Decimal
    sort_order: int


# --------------------------------------------------------------------------- rate cards


class RateCardLineIn(InputSchema):
    role_key: Key
    seniority: Seniority
    hourly_rate: Rate


class RateCardLineOut(Schema):
    role_key: str
    seniority: Seniority
    hourly_rate: Decimal


class RateCardCreate(InputSchema):
    name: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    currency: Currency
    effective_from: date
    notes: Annotated[str, StringConstraints(max_length=1000)] = ""
    lines: list[RateCardLineIn] = Field(default_factory=list, max_length=200)


class RateCardUpdate(InputSchema):
    non_nullable: ClassVar[frozenset[str]] = frozenset(
        {"name", "currency", "effective_from", "notes", "lines"}
    )
    name: Annotated[str, StringConstraints(min_length=1, max_length=120)] | None = None
    currency: Currency | None = None
    effective_from: date | None = None
    notes: Annotated[str, StringConstraints(max_length=1000)] | None = None
    lines: list[RateCardLineIn] | None = Field(None, max_length=200)


class RateCardSummary(Schema):
    id: uuid.UUID
    name: str
    version_number: int
    version_label: str
    status: RateCardStatus
    currency: str
    effective_from: date
    is_sample: bool
    created_by: uuid.UUID | None
    approved_by: uuid.UUID | None
    approved_at: datetime | None
    retired_at: datetime | None
    created_at: datetime
    version: int


class RateCardDetail(RateCardSummary):
    notes: str
    lines: list[RateCardLineOut]


# --------------------------------------------------------------------------- estimates


class TaskFields(InputSchema):
    code: Code
    name: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    description: Annotated[str, StringConstraints(max_length=4000)] = ""
    deliverable: Annotated[str, StringConstraints(max_length=500)] = ""
    acceptance_criteria: Annotated[str, StringConstraints(max_length=1000)] = ""
    phase: Key
    category: WorkCategory
    role_key: Key
    seniority: Seniority
    effort_low_hours: Hours
    effort_likely_hours: Hours
    effort_high_hours: Hours
    depends_on: list[Code] = Field(default_factory=list, max_length=50)
    requirement_codes: list[Code] = Field(default_factory=list, max_length=50)
    uncertainty: Literal["low", "medium", "high"] = "medium"
    rationale: Annotated[str, StringConstraints(max_length=1000)] = ""


class TaskCreate(TaskFields):
    pass


class TaskUpdate(InputSchema):
    """PATCH: omitted fields stay unchanged; null is rejected (422)."""

    non_nullable: ClassVar[frozenset[str]] = frozenset(TaskFields.model_fields)
    code: Code | None = None
    name: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    description: Annotated[str, StringConstraints(max_length=4000)] | None = None
    deliverable: Annotated[str, StringConstraints(max_length=500)] | None = None
    acceptance_criteria: Annotated[str, StringConstraints(max_length=1000)] | None = None
    phase: Key | None = None
    category: WorkCategory | None = None
    role_key: Key | None = None
    seniority: Seniority | None = None
    effort_low_hours: Hours | None = None
    effort_likely_hours: Hours | None = None
    effort_high_hours: Hours | None = None
    depends_on: list[Code] | None = Field(None, max_length=50)
    requirement_codes: list[Code] | None = Field(None, max_length=50)
    uncertainty: Literal["low", "medium", "high"] | None = None
    rationale: Annotated[str, StringConstraints(max_length=1000)] | None = None


class TaskOut(Schema):
    id: uuid.UUID
    position: int
    code: str
    name: str
    description: str
    deliverable: str
    acceptance_criteria: str
    phase: str
    category: WorkCategory
    role_key: str
    seniority: Seniority
    effort_low_hours: Decimal
    effort_likely_hours: Decimal
    effort_high_hours: Decimal
    depends_on: list[str]
    requirement_codes: list[str]
    uncertainty: str
    rationale: str


class ThirdPartyCostIn(InputSchema):
    description: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    amount: Money
    currency: Currency | None = None  # defaults to the estimate currency
    recurring: bool = False


class ThirdPartyCostOut(Schema):
    id: uuid.UUID
    description: str
    amount: Decimal
    currency: str
    recurring: bool


class DiscountIn(InputSchema):
    description: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    kind: DiscountKind
    # Percent discounts are fractions (0.05 = 5%); amount discounts are in the estimate currency.
    value: Annotated[Decimal, Field(ge=0, le=1_000_000_000, max_digits=14, decimal_places=4)]


class DiscountOut(Schema):
    id: uuid.UUID
    description: str
    kind: DiscountKind
    value: Decimal


class EstimateUpdate(InputSchema):
    non_nullable: ClassVar[frozenset[str]] = frozenset(
        {"start_date", "allocation", "assumptions", "exclusions"}
    )
    start_date: date | None = None
    # Headcount per pool "role_key:seniority", 0.25 to 20.
    allocation: dict[str, Annotated[Decimal, Field(ge=0.25, le=20, decimal_places=2)]] | None = (
        Field(None, max_length=50)
    )
    assumptions: list[Note] | None = Field(None, max_length=30)
    exclusions: list[Note] | None = Field(None, max_length=30)


class DraftRequest(InputSchema):
    # auto: AI draft from analysed requirements, template fallback when there are none.
    mode: Literal["auto", "template"] = "auto"


class EstimateSummary(Schema):
    id: uuid.UUID
    prospect_id: uuid.UUID
    version_number: int
    state: EstimateState
    source: str
    pricing_status: str
    currency: str
    total_base: Decimal | None
    rate_card_version: str | None
    input_hash: str
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class EstimateDetail(EstimateSummary):
    version: int
    start_date: date
    allocation: dict[str, Decimal]
    assumptions: list[str]
    exclusions: list[str]
    rate_card_id: uuid.UUID | None
    estimator_version: str
    analysis_run_id: uuid.UUID | None
    tasks: list[TaskOut]
    third_party_costs: list[ThirdPartyCostOut]
    discounts: list[DiscountOut]
    result: EstimateResult
    # True when the approved rate card differs from the one this result used: recalculate.
    rate_card_outdated: bool = False
