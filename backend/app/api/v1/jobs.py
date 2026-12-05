import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.api.deps import SessionDep, require
from app.core.permissions import Permission
from app.core.principal import Principal
from app.db.session import get_sessionmaker
from app.models.jobs import TERMINAL_JOB_STATUSES, Job
from app.repositories.pagination import apply_keyset, split_page
from app.schemas.common import Page
from app.schemas.jobs import JobOut
from app.services.jobs import get_job_or_404

router = APIRouter(tags=["jobs"])
Reader = Annotated[Principal, Depends(require(Permission.PROSPECT_READ))]
POLL_SECONDS = 1.0
MAX_STREAM_SECONDS = 600
HEARTBEAT_SECONDS = 15


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: uuid.UUID, principal: Reader, session: SessionDep) -> JobOut:
    return JobOut.model_validate(await get_job_or_404(session, principal, job_id))


@router.get("/prospects/{prospect_id}/jobs", response_model=Page[JobOut])
async def list_jobs(
    prospect_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[JobOut]:
    stmt = select(Job).where(
        Job.workspace_id == principal.workspace_id, Job.prospect_id == prospect_id
    )
    rows = list((await session.scalars(apply_keyset(stmt, Job, cursor, limit))).all())
    items, next_cursor = split_page(rows, limit)
    return Page(items=[JobOut.model_validate(j) for j in items], next_cursor=next_cursor)


@router.get("/jobs/{job_id}/events", response_class=StreamingResponse)
async def job_events(
    job_id: uuid.UUID, request: Request, principal: Reader, session: SessionDep
) -> StreamingResponse:
    """Server-sent events. The persisted state is sent first, then every change, ending at a
    terminal state. Clients reconnect by job ID; the stream holds no transaction open."""
    await get_job_or_404(session, principal, job_id)  # authorisation before streaming
    await session.close()
    workspace_id = principal.workspace_id

    async def stream() -> AsyncIterator[str]:
        last: str | None = None
        idle = 0.0
        loop = asyncio.get_running_loop()
        deadline = loop.time() + MAX_STREAM_SECONDS
        yield "retry: 3000\n\n"
        while loop.time() < deadline and not await request.is_disconnected():
            async with get_sessionmaker()() as s:
                job = await s.scalar(
                    select(Job).where(Job.workspace_id == workspace_id, Job.id == job_id)
                )
            if job is None:
                return
            payload = JobOut.model_validate(job).model_dump_json()
            if payload != last:
                last, idle = payload, 0.0
                yield f"event: job\ndata: {payload}\n\n"
                if job.status in TERMINAL_JOB_STATUSES:
                    return
            elif idle >= HEARTBEAT_SECONDS:
                idle = 0.0
                yield ": keep-alive\n\n"
            await asyncio.sleep(POLL_SECONDS)
            idle += POLL_SECONDS
        yield f"event: timeout\ndata: {json.dumps({'job_id': str(job_id)})}\n\n"

    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    return StreamingResponse(stream(), media_type="text/event-stream", headers=headers)
