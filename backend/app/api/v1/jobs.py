import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from redis.asyncio import Redis
from sqlalchemy import select

from app.api.deps import SessionDep, require
from app.core.config import get_settings
from app.core.permissions import Permission
from app.core.principal import Principal
from app.db.session import get_sessionmaker
from app.models.jobs import TERMINAL_JOB_STATUSES, Job
from app.repositories.pagination import apply_keyset, split_page
from app.schemas.common import Page
from app.schemas.jobs import JobOut
from app.services.jobs import get_job_or_404, job_channel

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
    job_type: Annotated[str | None, Query(max_length=60)] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[JobOut]:
    stmt = select(Job).where(
        Job.workspace_id == principal.workspace_id, Job.prospect_id == prospect_id
    )
    if job_type:
        stmt = stmt.where(Job.job_type == job_type)
    rows = list((await session.scalars(apply_keyset(stmt, Job, cursor, limit))).all())
    items, next_cursor = split_page(rows, limit)
    return Page(items=[JobOut.model_validate(j) for j in items], next_cursor=next_cursor)


async def _load_job_payload(workspace_id: uuid.UUID, job_id: uuid.UUID) -> tuple[str, str] | None:
    async with get_sessionmaker()() as s:
        job = await s.scalar(select(Job).where(Job.workspace_id == workspace_id, Job.id == job_id))
    if job is None:
        return None
    return job.status.value, JobOut.model_validate(job).model_dump_json()


@router.get("/jobs/{job_id}/events", response_class=StreamingResponse)
async def job_events(
    job_id: uuid.UUID, request: Request, principal: Reader, session: SessionDep
) -> StreamingResponse:
    """Server-sent events via Redis Pub/Sub (zero DB polling). Reads persisted state first,
    then streams live updates until a terminal state."""
    await get_job_or_404(session, principal, job_id)  # authorisation before streaming
    await session.close()
    workspace_id = principal.workspace_id
    terminal = {s.value for s in TERMINAL_JOB_STATUSES}

    async def stream() -> AsyncIterator[str]:
        last: str | None = None
        idle = 0.0
        loop = asyncio.get_running_loop()
        deadline = loop.time() + MAX_STREAM_SECONDS
        yield "retry: 3000\n\n"

        redis_client: Redis | None = None
        pubsub = None
        try:
            try:
                redis_client = Redis.from_url(
                    get_settings().redis_url.get_secret_value(), decode_responses=True
                )
                pubsub = redis_client.pubsub()
                await pubsub.subscribe(job_channel(job_id))
            except Exception:
                pubsub = None

            # Read persisted state after subscribing so no update is missed.
            initial = await _load_job_payload(workspace_id, job_id)
            if initial is None:
                return
            status_val, payload = initial
            last = payload
            yield f"event: job\ndata: {payload}\n\n"
            if status_val in terminal:
                return

            while loop.time() < deadline and not await request.is_disconnected():
                if pubsub is not None:
                    try:
                        msg = await pubsub.get_message(
                            ignore_subscribe_messages=True, timeout=POLL_SECONDS
                        )
                    except Exception:
                        pubsub = None
                        continue
                    if msg is not None and msg.get("type") == "message":
                        data = str(msg["data"])
                        if data != last:
                            last, idle = data, 0.0
                            yield f"event: job\ndata: {data}\n\n"
                            if json.loads(data).get("status") in terminal:
                                return
                        continue
                    idle += POLL_SECONDS
                    if idle >= HEARTBEAT_SECONDS:
                        idle = 0.0
                        snap = await _load_job_payload(workspace_id, job_id)
                        if snap is None:
                            return
                        status_val, payload = snap
                        if payload != last:
                            last = payload
                            yield f"event: job\ndata: {payload}\n\n"
                            if status_val in terminal:
                                return
                        else:
                            yield ": keep-alive\n\n"
                else:
                    await asyncio.sleep(POLL_SECONDS)
                    snap = await _load_job_payload(workspace_id, job_id)
                    if snap is None:
                        return
                    status_val, payload = snap
                    if payload != last:
                        last, idle = payload, 0.0
                        yield f"event: job\ndata: {payload}\n\n"
                        if status_val in terminal:
                            return
                    elif idle >= HEARTBEAT_SECONDS:
                        idle = 0.0
                        yield ": keep-alive\n\n"
                    idle += POLL_SECONDS
            yield f"event: timeout\ndata: {json.dumps({'job_id': str(job_id)})}\n\n"
        finally:
            if pubsub is not None:
                with contextlib.suppress(Exception):
                    await pubsub.unsubscribe(job_channel(job_id))
                    await pubsub.aclose()
            if redis_client is not None:
                with contextlib.suppress(Exception):
                    await redis_client.aclose()

    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    return StreamingResponse(stream(), media_type="text/event-stream", headers=headers)
