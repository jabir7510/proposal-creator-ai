"""Base for job-backed Celery tasks.

    @job_task("ingestion.parse_document", queue="ingestion")
    async def parse_document(ctx: JobContext, document_id: str) -> dict[str, object]:
        await ctx.progress(30, "extracting")
        ...                                   # raise PermanentJobError / TransientJobError
        return {"pages": 12}                  # small summary stored on the job

Guarantees: re-reads the job first and skips terminal jobs (at-least-once delivery is safe);
persists progress before notifying; retries only TransientJobError with exponential backoff and
jitter; failures store a safe error code and message, never the exception text.
"""

import asyncio
import random
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.models.jobs import TERMINAL_JOB_STATUSES, Job, JobStatus
from app.services.jobs import publish_job_event, transition
from app.workers.celery_app import celery_app

log = structlog.get_logger("worker")


class PermanentJobError(Exception):
    """Invalid input or policy violation: fail now, never retry."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


class TransientJobError(Exception):
    """Network/provider hiccup: retry with backoff up to the job's max_retries."""

    def __init__(self, code: str, message: str = "Temporary failure, retrying") -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


@asynccontextmanager
async def worker_sessionmaker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Each task runs in its own event loop, so it gets its own engine (no pooled connections
    bound to an old loop)."""
    engine = create_async_engine(get_settings().database_url.get_secret_value(), poolclass=NullPool)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@dataclass
class JobContext:
    job_id: uuid.UUID
    workspace_id: uuid.UUID
    prospect_id: uuid.UUID | None
    entity_id: uuid.UUID | None
    sessionmaker: async_sessionmaker[AsyncSession]

    async def progress(self, percent: int, stage: str) -> None:
        async with self.sessionmaker() as session:
            job = await session.get_one(Job, self.job_id)
            if job.status == JobStatus.RUNNING:
                job.progress_percent = max(0, min(99, percent))
                job.current_stage = stage
                await session.commit()
                await publish_job_event(job)

    async def is_cancelled(self) -> bool:
        async with self.sessionmaker() as session:
            job = await session.get_one(Job, self.job_id)
            return job.status == JobStatus.CANCELLED


Handler = Callable[..., Awaitable[dict[str, Any] | None]]


def _backoff(retry_count: int) -> float:
    return float(min(300, 2**retry_count * 5) + random.uniform(0, 3))  # noqa: S311


def _is_stale(job: Job, stale_after_seconds: int) -> bool:
    started = job.started_at
    return (
        started is not None and (datetime.now(UTC) - started).total_seconds() > stale_after_seconds
    )


async def run_job(
    job_id: uuid.UUID,
    handler: Handler,
    kwargs: dict[str, Any],
    *,
    stale_after_seconds: int = 600,
    task_name: str | None = None,
) -> float | None:
    """Executes one attempt. Returns a retry delay in seconds, or None when finished.

    A job still `running` past `stale_after_seconds` belongs to a crashed worker (the broker
    redelivers only after its visibility timeout): it counts as a failed attempt and is retried,
    or failed when retries are exhausted. A fresh `running` job is owned by another worker.
    """
    async with worker_sessionmaker() as sm:
        async with sm() as session:
            job = await session.get(Job, job_id, with_for_update=True)
            if (
                job is not None
                and job.status == JobStatus.RUNNING
                and _is_stale(job, stale_after_seconds)
            ):
                log.warning("job_recovered_after_crash", job_id=str(job_id))
                transition(job, JobStatus.QUEUED)
                job.retry_count += 1
                if job.retry_count > job.max_retries:
                    transition(job, JobStatus.FAILED)
                    job.safe_error_code = "worker_crashed"
                    job.safe_error_message = "Processing stopped unexpectedly"
                    await session.commit()
                    await publish_job_event(job)
                    return None
            if (
                job is None
                or job.status in TERMINAL_JOB_STATUSES
                or job.status == JobStatus.RUNNING
            ):
                # Duplicate delivery or another worker owns it.
                log.info("job_skipped", job_id=str(job_id), status=job.status if job else None)
                return None
            transition(job, JobStatus.RUNNING)
            ctx = JobContext(job.id, job.workspace_id, job.prospect_id, job.entity_id, sm)
            await session.commit()
            await publish_job_event(job)

        tokens = structlog.contextvars.bind_contextvars(
            correlation_id=job.correlation_id,
            job_id=str(job_id),
            workspace_id=str(ctx.workspace_id),
            prospect_id=str(ctx.prospect_id) if ctx.prospect_id else None,
            task_name=task_name or job.job_type,
        )
        try:
            outcome: tuple[JobStatus, str | None, str | None, dict[str, Any]]
            delay: float | None = None
            try:
                summary = await handler(ctx, **kwargs) or {}
                outcome = (JobStatus.SUCCEEDED, None, None, summary)
            except PermanentJobError as exc:
                outcome = (JobStatus.FAILED, exc.code, exc.safe_message, {})
            except TransientJobError as exc:
                outcome = (JobStatus.QUEUED, exc.code, exc.safe_message, {})
            except Exception as exc:
                log.exception("job_crashed", error=type(exc).__name__)
                outcome = (JobStatus.QUEUED, "internal_error", "Unexpected error, retrying", {})

            async with sm() as session:
                job = await session.get_one(Job, job_id, with_for_update=True)
                if job.status == JobStatus.CANCELLED:
                    await session.commit()
                    return None
                status, code, message, summary = outcome
                if status == JobStatus.QUEUED and job.retry_count >= job.max_retries:
                    status, message = JobStatus.FAILED, "Failed after several retries"
                if status == JobStatus.QUEUED:
                    job.retry_count += 1
                    delay = _backoff(job.retry_count)
                transition(job, status)
                job.safe_error_code, job.safe_error_message = code, message
                if summary:
                    job.result = summary
                await session.commit()
                await publish_job_event(job)
                log.info("job_finished", status=status.value, error_code=code)
            return delay
        finally:
            structlog.contextvars.reset_contextvars(**tokens)


def job_task(name: str, *, queue: str, soft_time_limit: int = 540) -> Callable[[Handler], Any]:
    def decorator(handler: Handler) -> Any:
        @celery_app.task(
            name=name,
            bind=True,
            queue=queue,
            soft_time_limit=soft_time_limit,
            # The hard limit must stay above the soft one, or Celery refuses to schedule retries.
            time_limit=soft_time_limit + 60,
            acks_late=True,
            max_retries=None,
        )
        def task(self: Any, /, job_id: str, **kwargs: Any) -> None:
            delay = asyncio.run(
                run_job(
                    uuid.UUID(job_id),
                    handler,
                    kwargs,
                    stale_after_seconds=soft_time_limit + 60,
                    task_name=name,
                )
            )
            if delay is not None:
                raise self.retry(countdown=delay, kwargs={"job_id": job_id, **kwargs})

        task.handler = handler  # type: ignore[attr-defined]  # tests call run_job directly
        return task

    return decorator
