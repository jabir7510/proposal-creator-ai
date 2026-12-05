import uuid
from datetime import datetime
from typing import Any

from app.models.jobs import JobStatus
from app.schemas.common import Schema


class JobOut(Schema):
    id: uuid.UUID
    job_type: str
    prospect_id: uuid.UUID | None
    entity_id: uuid.UUID | None
    status: JobStatus
    current_stage: str | None
    progress_percent: int
    retry_count: int
    safe_error_code: str | None
    safe_error_message: str | None
    result: dict[str, Any]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class JobAccepted(Schema):
    """Response body of every `202 Accepted` job-creating endpoint."""

    job_id: uuid.UUID
    status: JobStatus
