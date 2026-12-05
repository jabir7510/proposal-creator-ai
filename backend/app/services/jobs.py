"""Job creation and the single state-transition function for jobs (CLAUDE.md section 12)."""

import contextlib
import uuid
from datetime import UTC, datetime
from typing import Any

import structlog
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal
from app.models.jobs import TERMINAL_JOB_STATUSES, Job, JobStatus, OutboxEvent
from app.schemas.jobs import JobOut

ALLOWED: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.QUEUED: frozenset({JobStatus.RUNNING, JobStatus.CANCELLED, JobStatus.FAILED}),
    JobStatus.RUNNING: frozenset(
        {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.QUEUED}
    ),  # running -> queued only for retry
    JobStatus.SUCCEEDED: frozenset(),
    JobStatus.FAILED: frozenset(),
    JobStatus.CANCELLED: frozenset(),
}


def create_job(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    job_type: str,
    task_name: str,
    queue: str,
    prospect_id: uuid.UUID | None = None,
    entity_id: uuid.UUID | None = None,
    created_by: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
    max_retries: int = 3,
) -> Job:
    """Adds the job and its outbox event to the caller's transaction (caller commits).

    The task receives `job_id` plus `payload`; payload holds IDs only, never file contents.
    """
    correlation_id = structlog.contextvars.get_contextvars().get("correlation_id")
    job = Job(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        prospect_id=prospect_id,
        entity_id=entity_id,
        job_type=job_type,
        status=JobStatus.QUEUED,
        progress_percent=0,
        retry_count=0,
        max_retries=max_retries,
        created_by=created_by,
        correlation_id=correlation_id,
        result={},
    )
    session.add(job)
    session.add(
        OutboxEvent(
            task_name=task_name,
            queue=queue,
            payload={"job_id": str(job.id), **(payload or {})},
            job_id=job.id,
            correlation_id=correlation_id,
        )
    )
    return job


def transition(job: Job, new_status: JobStatus) -> None:
    if new_status not in ALLOWED[job.status]:
        raise ConflictError(
            f"Job cannot move from {job.status.value} to {new_status.value}",
            code="invalid_job_transition",
        )
    now = datetime.now(UTC)
    if new_status == JobStatus.RUNNING:
        job.started_at = now  # start of the current attempt (used to detect crashed workers)
    if new_status in TERMINAL_JOB_STATUSES:
        job.finished_at = now
        if new_status == JobStatus.SUCCEEDED:
            job.progress_percent = 100
    job.status = new_status


async def get_job_or_404(session: AsyncSession, principal: Principal, job_id: uuid.UUID) -> Job:
    job = await session.scalar(
        select(Job).where(Job.workspace_id == principal.workspace_id, Job.id == job_id)
    )
    if job is None:
        raise NotFoundError("Job not found")
    return job


def job_channel(job_id: uuid.UUID) -> str:
    return f"job_events:{job_id}"


async def publish_job_event(job: Job) -> None:
    """Best-effort Redis Pub/Sub push so SSE listeners wake immediately without DB polling."""
    payload = JobOut.model_validate(job).model_dump_json()
    client: Redis | None = None
    with contextlib.suppress(Exception):
        client = Redis.from_url(
            get_settings().redis_url.get_secret_value(),
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
        )
        await client.publish(job_channel(job.id), payload)
    if client is not None:
        with contextlib.suppress(Exception):
            await client.aclose()
