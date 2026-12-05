"""Password-reset email task (queue `email`). Messages carry the request ID only."""

import asyncio
import random
import uuid
from typing import Any

import structlog

from app.core.config import get_settings
from app.providers.email import (
    EmailOutcomeUnknownError,
    EmailRejectedError,
    EmailUnavailableError,
    get_email_provider,
)
from app.services import password_reset
from app.workers.base import worker_sessionmaker
from app.workers.celery_app import celery_app

log = structlog.get_logger("tasks_auth")
MAX_RETRIES = 5


async def run(reset_id: uuid.UUID) -> str:
    async with worker_sessionmaker() as sm:
        return await password_reset.send_reset(sm, get_settings(), reset_id, get_email_provider())


@celery_app.task(
    name=password_reset.SEND_TASK, bind=True, queue="email", soft_time_limit=120, acks_late=True
)
def send_password_reset(self: Any, /, reset_id: str) -> str:
    try:
        return asyncio.run(run(uuid.UUID(reset_id)))
    except EmailUnavailableError as exc:  # could not connect: provably not sent, retry
        if self.request.retries >= MAX_RETRIES:
            log.warning("password_reset_gave_up", code=exc.code)
            return "failed"
        raise self.retry(countdown=2**self.request.retries * 15 + random.uniform(0, 10)) from exc  # noqa: S311 (jitter)
    except (EmailRejectedError, EmailOutcomeUnknownError) as exc:
        # Never resent blindly; the user can request another link.
        log.warning("password_reset_not_sent", error=type(exc).__name__)
        return "failed"
