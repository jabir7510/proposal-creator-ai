"""Estimation tasks: they only delegate to services."""

import uuid
from typing import Any

from app.services import wbs_drafting
from app.services.estimation import DRAFT_QUEUE, DRAFT_TASK
from app.workers.base import JobContext, PermanentJobError, TransientJobError, job_task


@job_task(DRAFT_TASK, queue=DRAFT_QUEUE)
async def draft_wbs(
    ctx: JobContext, mode: str = "auto", user_id: str | None = None
) -> dict[str, Any]:
    if ctx.prospect_id is None:
        raise PermanentJobError("invalid_job", "Draft job has no lead")
    try:
        return await wbs_drafting.run_draft(
            ctx.sessionmaker,
            job_id=ctx.job_id,
            workspace_id=ctx.workspace_id,
            prospect_id=ctx.prospect_id,
            user_id=uuid.UUID(user_id) if user_id else None,
            mode=mode,
            progress=ctx.progress,
        )
    except wbs_drafting.DraftError as exc:
        if exc.retryable:
            raise TransientJobError(exc.code) from exc
        raise PermanentJobError(exc.code, exc.safe_message) from exc
