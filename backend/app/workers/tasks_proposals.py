"""Proposal rendering task (queue `documents`). Delegates to `services.proposal_render`."""

import uuid

from app.services.proposal_render import RenderFailure, render_revision
from app.workers.base import JobContext, PermanentJobError, TransientJobError, job_task


@job_task("documents.render_proposal", queue="documents", soft_time_limit=300)
async def render_proposal(ctx: JobContext, revision_id: str) -> dict[str, object]:
    try:
        return await render_revision(
            ctx.sessionmaker,
            job_id=ctx.job_id,
            workspace_id=ctx.workspace_id,
            revision_id=uuid.UUID(revision_id),
            progress=ctx.progress,
        )
    except RenderFailure as exc:
        if exc.transient:
            raise TransientJobError(exc.code) from exc
        raise PermanentJobError(exc.code, exc.message) from exc
