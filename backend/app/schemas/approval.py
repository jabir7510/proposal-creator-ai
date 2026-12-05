import uuid
from datetime import datetime
from typing import ClassVar

from pydantic import EmailStr, Field, field_validator

from app.models.proposals import ApprovalDecision, EmailDeliveryStatus, ProposalStatus
from app.providers.email import FORBIDDEN_HEADER_CHARS as _HEADER_BREAKS
from app.schemas.common import InputSchema, Schema
from app.schemas.jobs import JobAccepted


def _no_control_chars(value: str, allowed: str = "") -> str:
    if any(c in _HEADER_BREAKS and c not in allowed for c in value):
        raise ValueError("must not contain line breaks")
    if any((ord(c) < 32 or ord(c) == 127) and c not in allowed for c in value):
        raise ValueError("must not contain control characters")
    return value


class EmailDraftIn(InputSchema):
    non_nullable: ClassVar[frozenset[str]] = frozenset({"recipient_email", "subject", "body"})

    recipient_email: EmailStr = Field(max_length=320)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20_000)

    @field_validator("recipient_email", mode="before")
    @classmethod
    def _recipient(cls, value: object) -> object:
        if isinstance(value, str):
            _no_control_chars(value)
            if any(c in value for c in "<>,;"):
                raise ValueError("must be a single plain email address")
        return value

    @field_validator("subject")
    @classmethod
    def _subject(cls, value: str) -> str:
        return _no_control_chars(value)

    @field_validator("body")
    @classmethod
    def _body(cls, value: str) -> str:
        value = value.replace("\r\n", "\n").replace("\r", "\n")
        return _no_control_chars(value, allowed="\n\t")


class DecisionIn(InputSchema):
    comment: str | None = Field(None, max_length=2000)


class ReviewResolutionIn(InputSchema):
    non_nullable = frozenset({"delivered", "note"})
    delivered: bool
    note: str = Field(min_length=3, max_length=1000)


class ApprovalEventOut(Schema):
    id: uuid.UUID
    revision_id: uuid.UUID
    decision: ApprovalDecision
    actor_id: uuid.UUID | None
    actor_name: str | None = None
    revision_hash: str
    artifact_sha256: str | None
    recipient_email: str | None
    subject: str | None
    body_sha256: str | None
    comment: str | None
    created_at: datetime


class EmailDeliveryOut(Schema):
    id: uuid.UUID
    proposal_id: uuid.UUID
    revision_id: uuid.UUID
    approval_event_id: uuid.UUID | None
    status: EmailDeliveryStatus
    recipient_email: str
    subject: str
    body: str
    body_sha256: str
    artifact_sha256: str
    provider_message_id: str | None
    safe_error_code: str | None
    attempted_at: datetime | None
    sent_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ProposalBrief(Schema):
    id: uuid.UUID
    prospect_id: uuid.UUID
    title: str
    status: ProposalStatus
    current_revision_number: int
    version: int


class RevisionBrief(Schema):
    id: uuid.UUID
    number: int
    content_hash: str
    created_at: datetime


class PdfLink(Schema):
    sha256: str
    size_bytes: int
    url: str
    url_expires_in_seconds: int


class PreviewLink(Schema):
    page: int
    url: str


class ApprovalView(Schema):
    proposal: ProposalBrief
    revision: RevisionBrief | None
    pdf: PdfLink | None
    previews: list[PreviewLink]
    # The latest submission/approval if it still applies to the current revision.
    binding: ApprovalEventOut | None
    history: list[ApprovalEventOut]
    email: EmailDeliveryOut | None
    email_send_enabled: bool
    approval_requires_second_person: bool


class EmailSendAccepted(JobAccepted):
    delivery_id: uuid.UUID
