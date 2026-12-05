"""Email delivery task (queue `email`). Delegates to services.email.

Not built with `job_task` alone: `run_job` skips a job that is still `running`, which is exactly
the state a worker crash mid-send leaves behind. Each attempt therefore first runs
`recover_interrupted_attempt`, which sends such a delivery to review instead of leaving it stuck.
"""

import asyncio
import uuid
from typing import Any

from app.providers.email import get_email_provider
from app.services import email as email_service
from app.workers.base import JobContext, run_job, worker_sessionmaker
from app.workers.celery_app import celery_app


async def _handler(ctx: JobContext, delivery_id: str) -> dict[str, Any]:
    return await email_service.deliver(
        ctx.sessionmaker, ctx.job_id, uuid.UUID(delivery_id), get_email_provider()
    )


async def attempt(job_id: uuid.UUID, delivery_id: uuid.UUID) -> float | None:
    async with worker_sessionmaker() as sm:
        await email_service.recover_interrupted_attempt(sm, job_id, delivery_id)
    return await run_job(job_id, _handler, {"delivery_id": str(delivery_id)})


@celery_app.task(
    name=email_service.SEND_TASK,
    bind=True,
    queue="email",
    soft_time_limit=180,
    acks_late=True,
    max_retries=None,
)
def send_email(self: Any, /, job_id: str, delivery_id: str) -> None:
    delay = asyncio.run(attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)))
    if delay is not None:
        raise self.retry(countdown=delay, kwargs={"job_id": job_id, "delivery_id": delivery_id})
