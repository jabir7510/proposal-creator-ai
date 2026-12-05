"""Jobs, outbox, base task, idempotency, storage and the fake AI provider."""

import asyncio
import uuid
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError
from app.core.permissions import Role
from app.core.principal import Principal
from app.models.jobs import Job, JobStatus, OutboxEvent
from app.providers.ai.base import EmbedKind, StructuredRequest
from app.providers.ai.fake import FakeAIProvider, register_fake
from app.providers.storage import Keys, get_storage, safe_filename
from app.schemas.jobs import JobAccepted
from app.services import jobs as job_service
from app.services.idempotency import run_idempotent
from app.services.outbox import publish_pending
from app.workers.base import JobContext, PermanentJobError, TransientJobError, run_job
from tests.integration.conftest import MakeMember, MakeWorkspace


async def _principal(make_workspace: MakeWorkspace, make_member: MakeMember) -> Principal:
    m = await make_member(await make_workspace(), Role.SALES)
    return Principal(m.user_id, m.workspace_id, m.role, m.email, "x")


async def _job(session: AsyncSession, p: Principal, max_retries: int = 2) -> Job:
    job = job_service.create_job(
        session,
        workspace_id=p.workspace_id,
        job_type="test",
        task_name="test.task",
        queue="ingestion",
        payload={"thing_id": "abc"},
        max_retries=max_retries,
    )
    await session.commit()
    return job


async def test_job_and_outbox_commit_together_and_publish_once(
    session: AsyncSession, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    p = await _principal(make_workspace, make_member)
    job = await _job(session, p)
    sent: list[tuple[str, dict[str, Any]]] = []
    assert await publish_pending(session, lambda t, q, payload, c: sent.append((t, payload))) == 1
    assert await publish_pending(session, lambda *a: sent.append(("dup", {}))) == 0
    assert sent == [("test.task", {"job_id": str(job.id), "thing_id": "abc"})]


async def test_outbox_keeps_event_when_broker_down(
    session: AsyncSession, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    await _job(session, await _principal(make_workspace, make_member))

    def down(*_: object) -> None:
        raise ConnectionError

    assert await publish_pending(session, down) == 0
    event = await session.scalar(select(OutboxEvent))
    assert event is not None and event.published_at is None and event.attempts == 1


@pytest.mark.parametrize(
    ("error", "final", "delay"),
    [
        (None, JobStatus.SUCCEEDED, False),
        (PermanentJobError("unsupported_file", "File type not supported"), JobStatus.FAILED, False),
        (TransientJobError("provider_timeout"), JobStatus.QUEUED, True),
        (RuntimeError("secret detail"), JobStatus.QUEUED, True),
    ],
)
async def test_run_job_outcomes(
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
    error: Exception | None,
    final: JobStatus,
    delay: bool,
) -> None:
    job = await _job(session, await _principal(make_workspace, make_member))

    async def handler(ctx: JobContext, thing_id: str) -> dict[str, object]:
        await ctx.progress(40, "working")
        if error:
            raise error
        return {"thing": thing_id}

    retry_delay = await run_job(job.id, handler, {"thing_id": "abc"})
    await session.refresh(job)
    assert job.status == final
    assert (retry_delay is not None) is delay
    assert "secret detail" not in (job.safe_error_message or "")
    if final == JobStatus.SUCCEEDED:
        assert job.progress_percent == 100 and job.result == {"thing": "abc"}


async def test_retries_are_bounded_and_terminal_jobs_are_skipped(
    session: AsyncSession, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    job = await _job(session, await _principal(make_workspace, make_member), max_retries=1)
    calls = 0

    async def flaky(ctx: JobContext) -> None:
        nonlocal calls
        calls += 1
        raise TransientJobError("provider_timeout")

    assert await run_job(job.id, flaky, {}) is not None  # retry 1
    assert await run_job(job.id, flaky, {}) is None  # exhausted -> failed
    assert await run_job(job.id, flaky, {}) is None  # duplicate delivery after terminal: skipped
    await session.refresh(job)
    assert (job.status, job.retry_count, calls) == (JobStatus.FAILED, 1, 2)


def test_job_transitions() -> None:
    job = Job(status=JobStatus.SUCCEEDED)
    with pytest.raises(ConflictError):
        job_service.transition(job, JobStatus.RUNNING)


async def test_idempotency_replay_conflict_and_race(
    session: AsyncSession, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    p = await _principal(make_workspace, make_member)
    created: list[uuid.UUID] = []

    async def action(s: AsyncSession = session) -> JobAccepted:
        job = job_service.create_job(
            s, workspace_id=p.workspace_id, job_type="t", task_name="t", queue="ingestion"
        )
        created.append(job.id)
        return JobAccepted(job_id=job.id, status=job.status)

    first = await run_idempotent(
        session, p, scope="s", key="k1", body={"a": 1}, response_model=JobAccepted, action=action
    )
    again = await run_idempotent(
        session, p, scope="s", key="k1", body={"a": 1}, response_model=JobAccepted, action=action
    )
    assert first == again and len(created) == 1
    with pytest.raises(ConflictError):
        await run_idempotent(
            session,
            p,
            scope="s",
            key="k1",
            body={"a": 2},
            response_model=JobAccepted,
            action=action,
        )

    # Two concurrent requests with one key produce one job.
    from app.db.session import get_sessionmaker

    async def concurrent() -> JobAccepted:
        async with get_sessionmaker()() as s:
            return await run_idempotent(
                s,
                p,
                scope="s",
                key="k2",
                body={},
                response_model=JobAccepted,
                action=lambda: action(s),
            )

    a, b = await asyncio.gather(concurrent(), concurrent())
    assert a.job_id == b.job_id
    jobs = await session.scalars(select(Job).where(Job.id.in_(created)))
    assert len(jobs.all()) == 2  # k1 + k2 committed; the losing k2 attempt rolled back


async def test_storage_roundtrip_presign_and_scoped_delete() -> None:
    storage = get_storage()
    ws, prospect, doc = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    key = Keys.upload(ws, prospect, doc, "../../etc/passwd")
    assert ".." not in key and key.endswith(f"/uploads/{doc}/passwd")
    digest = await storage.put_bytes(storage.uploads, key, b"hello", "text/plain")
    info = await storage.head(storage.uploads, key)
    assert info is not None and info.size == 5 and info.metadata["sha256"] == digest
    assert await storage.get_bytes(storage.uploads, key) == b"hello"
    with pytest.raises(ValueError):
        await storage.get_bytes(storage.uploads, key, max_bytes=2)
    url = await storage.presign_get(storage.uploads, key, "report.pdf")
    assert "X-Amz-Signature" in url and "X-Amz-Expires=300" in url
    with pytest.raises(ValueError):
        await storage.delete_prefix(storage.uploads, "workspaces/")
    assert await storage.delete_prefix(storage.uploads, Keys.prospect_prefix(ws, prospect)) == 1
    assert await storage.head(storage.uploads, key) is None


def test_safe_filename() -> None:
    assert safe_filename("Q3 report (final).PDF") == "Q3_report_final_.PDF"
    assert safe_filename("....") == "file"


class _Echo(BaseModel):
    refs: list[str]


@register_fake("test.echo")
def _echo(request: StructuredRequest) -> dict[str, object]:
    return {"refs": [s.ref for s in request.sources]}


async def test_fake_provider_is_deterministic() -> None:
    fake = FakeAIProvider(64)
    a, b = await fake.embed(
        ["policy renewal reminders", "policy renewal reminders"], EmbedKind.DOCUMENT
    )
    c = (await fake.embed(["actuarial reserving"], EmbedKind.QUERY))[0]
    assert a == b and len(a) == 64
    similarity = sum(x * y for x, y in zip(a, c, strict=True))
    assert similarity < 0.5
    result, usage = await fake.generate(StructuredRequest("test.echo", "v1", "x"), _Echo)
    assert result.refs == [] and usage.model == "fake"


async def test_new_revision_invalidates_approval(
    session: AsyncSession, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    from app.models.proposals import (
        ApprovalDecision,
        ApprovalEvent,
        EmailDelivery,
        EmailDeliveryStatus,
        Proposal,
        ProposalRevision,
        ProposalStatus,
    )
    from app.models.prospects import LeadSource, Prospect
    from app.services.proposal_state import on_new_revision, transition

    p = await _principal(make_workspace, make_member)
    prospect = Prospect(
        id=uuid.uuid4(),
        workspace_id=p.workspace_id,
        company_name="X",
        lead_source=LeadSource.MANUAL,
    )
    proposal = Proposal(
        id=uuid.uuid4(),
        workspace_id=p.workspace_id,
        prospect_id=prospect.id,
        title="T",
        status=ProposalStatus.APPROVED,
        current_revision_number=1,
    )
    r1 = ProposalRevision(
        id=uuid.uuid4(),
        workspace_id=p.workspace_id,
        proposal_id=proposal.id,
        number=1,
        content={},
        content_hash="a" * 64,
    )
    delivery = EmailDelivery(
        workspace_id=p.workspace_id,
        proposal_id=proposal.id,
        revision_id=r1.id,
        status=EmailDeliveryStatus.APPROVED,
        recipient_email="a@b.example.com",
        subject="s",
        body="b",
        body_sha256="c" * 64,
        artifact_sha256="d" * 64,
        idempotency_key="k",
    )
    session.add(prospect)
    await session.flush()
    session.add(proposal)
    await session.flush()
    session.add(r1)
    await session.flush()
    session.add(delivery)
    await session.commit()

    await on_new_revision(session, proposal, r1, p.user_id)
    await session.commit()
    await session.refresh(delivery)
    assert proposal.status == ProposalStatus.DRAFT
    assert delivery.status == EmailDeliveryStatus.CANCELLED
    events = (await session.scalars(select(ApprovalEvent))).all()
    assert [e.decision for e in events] == [ApprovalDecision.INVALIDATED]
    with pytest.raises(ConflictError):
        transition(proposal, ProposalStatus.SENT)

    # Revisions are immutable at the database level.
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError, match="immutable"):
        await session.execute(text("UPDATE proposal_revisions SET content_hash = 'x'"))
    await session.rollback()


async def test_stale_running_job_is_recovered_after_worker_crash(
    session: AsyncSession, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    from datetime import UTC, datetime, timedelta

    job = await _job(session, await _principal(make_workspace, make_member), max_retries=1)

    async def ok(ctx: JobContext) -> dict[str, object]:
        return {"done": True}

    job.status = JobStatus.RUNNING
    job.started_at = datetime.now(UTC)
    await session.commit()
    assert await run_job(job.id, ok, {}) is None  # fresh: owned by another worker
    await session.refresh(job)
    assert job.status == JobStatus.RUNNING

    job.started_at = datetime.now(UTC) - timedelta(hours=1)  # the owner crashed
    await session.commit()
    await run_job(job.id, ok, {}, stale_after_seconds=600)
    await session.refresh(job)
    assert (job.status, job.retry_count) == (JobStatus.SUCCEEDED, 1)

    # A second crash after retries are exhausted fails safely instead of looping.
    job2 = await _job(session, await _principal(make_workspace, make_member), max_retries=0)
    job2.status, job2.started_at = JobStatus.RUNNING, datetime.now(UTC) - timedelta(hours=1)
    await session.commit()
    await run_job(job2.id, ok, {})
    await session.refresh(job2)
    assert (job2.status, job2.safe_error_code) == (JobStatus.FAILED, "worker_crashed")
