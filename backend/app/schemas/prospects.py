import uuid
from datetime import datetime

from pydantic import Field, field_validator

from app.domain.validation import clean_text, normalize_email, normalize_website
from app.models.prospects import ConsentStatus, LeadSource, ProspectStatus
from app.schemas.common import InputSchema, Schema


def _short(value: str | None, limit: int = 200) -> str | None:
    if value is None:
        return None
    return clean_text(value, max_length=limit) or None


class ContactIn(InputSchema):
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(max_length=320)
    title: str | None = Field(None, max_length=200)
    phone: str | None = Field(None, max_length=50, pattern=r"^[0-9+() .-]*$")
    is_primary: bool = False

    _email = field_validator("email")(normalize_email)

    @field_validator("name", "title")
    @classmethod
    def _clean(cls, v: str | None) -> str | None:
        return _short(v)


class ContactUpdate(InputSchema):
    non_nullable = frozenset({"name", "email", "is_primary"})
    name: str | None = Field(None, min_length=1, max_length=200)
    email: str | None = Field(None, max_length=320)
    title: str | None = Field(None, max_length=200)
    phone: str | None = Field(None, max_length=50, pattern=r"^[0-9+() .-]*$")
    is_primary: bool | None = None

    @field_validator("email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        return None if v is None else normalize_email(v)


class ContactOut(Schema):
    id: uuid.UUID
    name: str
    email: str
    title: str | None
    phone: str | None
    is_primary: bool


class _ProspectFields(InputSchema):
    website: str | None = Field(None, max_length=2048)
    industry: str | None = Field(None, max_length=120)
    region: str | None = Field(None, max_length=120)
    problem_statement: str | None = Field(None, max_length=5000)

    @field_validator("website")
    @classmethod
    def _website(cls, v: str | None) -> str | None:
        return normalize_website(v) if v else None

    @field_validator("industry", "region")
    @classmethod
    def _clean(cls, v: str | None) -> str | None:
        return _short(v, 120)

    @field_validator("problem_statement")
    @classmethod
    def _problem(cls, v: str | None) -> str | None:
        return clean_text(v, max_length=5000, multiline=True) or None if v else None


class ProspectCreate(_ProspectFields):
    company_name: str = Field(min_length=1, max_length=200)
    consent_status: ConsentStatus = ConsentStatus.UNKNOWN
    consent_source: str | None = Field(None, max_length=200)
    contacts: list[ContactIn] = Field(default_factory=list, max_length=10)

    @field_validator("company_name")
    @classmethod
    def _company(cls, v: str) -> str:
        cleaned = clean_text(v, max_length=200)
        if not cleaned:
            raise ValueError("is required")
        return cleaned


class ProspectUpdate(_ProspectFields):
    non_nullable = frozenset({"company_name", "status", "consent_status"})
    company_name: str | None = Field(None, min_length=1, max_length=200)

    @field_validator("company_name")
    @classmethod
    def _company(cls, v: str | None) -> str | None:
        cleaned = clean_text(v, max_length=200) if v is not None else None
        if v is not None and not cleaned:
            raise ValueError("is required")
        return cleaned

    status: ProspectStatus | None = None
    consent_status: ConsentStatus | None = None
    consent_source: str | None = Field(None, max_length=200)
    owner_id: uuid.UUID | None = None


class ProspectSummary(Schema):
    id: uuid.UUID
    company_name: str
    website: str | None
    industry: str | None
    region: str | None
    status: ProspectStatus
    lead_source: LeadSource
    owner_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class ProspectDetail(ProspectSummary):
    problem_statement: str | None
    consent_status: ConsentStatus
    consent_source: str | None
    consent_recorded_at: datetime | None
    version: int
    contacts: list[ContactOut]


class DashboardSummary(Schema):
    total_prospects: int
    prospects_by_status: dict[ProspectStatus, int]
    recent_prospects: list[ProspectSummary]
