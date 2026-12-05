import uuid
from datetime import datetime

from pydantic import Field, computed_field, field_validator

from app.domain.validation import clean_text
from app.ingestion.errors import reject_message
from app.models.crawl import CrawlPageStatus
from app.models.documents import DocumentStatus
from app.schemas.common import InputSchema, Schema


class PresignRequest(InputSchema):
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0)

    @field_validator("filename")
    @classmethod
    def _name(cls, v: str) -> str:
        return clean_text(v, max_length=255)


class PresignResponse(Schema):
    document_id: uuid.UUID
    upload_url: str
    method: str = "PUT"
    headers: dict[str, str]  # must be sent exactly (the content type is signed)
    expires_at: datetime


class CompleteUploadRequest(InputSchema):
    document_id: uuid.UUID


class DocumentOut(Schema):
    id: uuid.UUID
    prospect_id: uuid.UUID
    original_filename: str
    extension: str
    content_type: str
    declared_size: int
    byte_size: int | None
    status: DocumentStatus
    reject_reason: str | None
    revision: int
    parser_version: str | None
    extraction_status: str | None
    coverage: float | None
    unit_count: int | None
    block_count: int | None
    warning_count: int
    last_job_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def reject_message(self) -> str | None:
        return reject_message(self.reject_reason)


class DownloadUrl(Schema):
    url: str
    expires_at: datetime


class CrawlRequest(InputSchema):
    """Optional tighter limits; the configured maximums always apply."""

    max_pages: int | None = Field(None, ge=1, le=500)
    max_depth: int | None = Field(None, ge=0, le=5)


class CrawlPageOut(Schema):
    id: uuid.UUID
    job_id: uuid.UUID
    url: str
    final_url: str | None
    depth: int
    status: CrawlPageStatus
    http_status: int | None
    content_type: str | None
    title: str | None
    content_hash: str | None
    byte_size: int | None
    error_code: str | None
    fetched_at: datetime | None
    created_at: datetime
