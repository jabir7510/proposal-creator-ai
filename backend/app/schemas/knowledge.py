import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, HttpUrl, PlainSerializer, StringConstraints

from app.models.knowledge import CapabilityKind, CapabilityStatus
from app.schemas.common import InputSchema, Schema

Text200 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Item = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Key = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z0-9][a-z0-9-]{0,79}$")]
OFFICIAL_HOSTS = ("ainsurtek.com", "www.ainsurtek.com")


def _official(url: HttpUrl) -> str:
    """Capability evidence comes only from the official public domain (spec section 2)."""
    if url.scheme != "https" or url.host not in OFFICIAL_HOSTS:
        raise ValueError("Source URLs must be https://ainsurtek.com pages")
    return str(url)


# Validated as an HttpUrl on the official domain, then stored and serialised as a plain string.
SourceUrl = Annotated[HttpUrl, AfterValidator(_official), PlainSerializer(str, return_type=str)]


class CapabilityFields(InputSchema):
    name: Text200
    kind: CapabilityKind
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    use_cases: list[Item] = Field(default_factory=list, max_length=30)
    industries: list[Item] = Field(default_factory=list, max_length=30)
    prerequisites: list[Item] = Field(default_factory=list, max_length=30)
    integration_needs: list[Item] = Field(default_factory=list, max_length=30)
    exclusions: list[Item] = Field(default_factory=list, max_length=30)
    source_urls: list[SourceUrl] = Field(min_length=1, max_length=10)
    evidence_date: date | None = None


class CapabilityCreate(CapabilityFields):
    key: Key


class CapabilityScrapeRequest(InputSchema):
    base_url: SourceUrl = Field(default=HttpUrl("https://ainsurtek.com/"))
    update_existing: bool = False


class CapabilityUpdate(InputSchema):
    non_nullable = frozenset(
        {
            "name",
            "kind",
            "category",
            "summary",
            "use_cases",
            "industries",
            "prerequisites",
            "integration_needs",
            "exclusions",
            "source_urls",
        }
    )
    name: Text200 | None = None
    kind: CapabilityKind | None = None
    category: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
        | None
    ) = None
    summary: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
        | None
    ) = None
    use_cases: list[Item] | None = Field(None, max_length=30)
    industries: list[Item] | None = Field(None, max_length=30)
    prerequisites: list[Item] | None = Field(None, max_length=30)
    integration_needs: list[Item] | None = Field(None, max_length=30)
    exclusions: list[Item] | None = Field(None, max_length=30)
    source_urls: list[SourceUrl] | None = Field(None, min_length=1, max_length=10)
    evidence_date: date | None = None


class CapabilityReview(InputSchema):
    decision: Literal["approve", "reject"]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None


class CapabilityOut(Schema):
    id: uuid.UUID
    key: str
    name: str
    kind: CapabilityKind
    category: str
    summary: str
    use_cases: list[str]
    industries: list[str]
    prerequisites: list[str]
    integration_needs: list[str]
    exclusions: list[str]
    source_urls: list[str]
    evidence_date: date | None
    status: CapabilityStatus
    review_note: str | None
    reviewed_by: uuid.UUID | None
    reviewed_at: datetime | None
    revision: int
    version: int
    created_at: datetime
    updated_at: datetime
