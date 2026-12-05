"""Approval workflow and approval-gated email delivery (phase 8)."""

import hashlib
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.permissions import Role
from app.models.audit import AuditEvent
from app.models.jobs import Job, JobStatus, OutboxEvent
from app.models.proposals import (
    ApprovalDecision,
    ApprovalEvent,
    EmailDelivery,
    EmailDeliveryStatus,
    Proposal,
    ProposalArtifact,
    ProposalRevision,
    ProposalStatus,
)
from app.providers.email import (
    EmailOutcomeUnknownError,
    EmailRejectedError,
    EmailUnavailableError,
)
from app.providers.storage import get_storage
from app.workers.tasks_email import attempt
from tests.approval_fixtures import *  # noqa: F403
from tests.approval_fixtures import (
    DRAFT,
    FakeEmailProvider,
    Team,
    approve_flow,
    draft,
    send,
)
from tests.approval_support import create_proposal, revise
from tests.integration.conftest import QueryCounter

ES = EmailDeliveryStatus


async def _delivery(session: AsyncSession, delivery_id: str) -> EmailDelivery:
    return await session.get_one(EmailDelivery, uuid.UUID(delivery_id), populate_existing=True)


async def _proposal(session: AsyncSession, team: Team) -> Proposal:
    return await session.get_one(Proposal, uuid.UUID(team.pid), populate_existing=True)


async def _job(session: AsyncSession, job_id: str) -> Job:
    return await session.get_one(Job, uuid.UUID(job_id), populate_existing=True)


async def _queued(client: AsyncClient, team: Team) -> tuple[str, str]:
    delivery_id = await approve_flow(client, team)
    r = await send(client, team, delivery_id)
    assert r.status_code == 202, r.text
    return delivery_id, r.json()["job_id"]


# --- happy path ----------------------------------------------------------------------------


@pytest.mark.usefixtures("send_enabled")
async def test_approved_email_is_sent_once_with_the_approved_pdf(
    client: AsyncClient, session: AsyncSession, team: Team, fake_smtp: FakeEmailProvider
) -> None:
    delivery_id, job_id = await _queued(client, team)
    assert (await _delivery(session, delivery_id)).status == ES.QUEUED
    outbox = await session.scalar(
        select(OutboxEvent).where(OutboxEvent.job_id == uuid.UUID(job_id))
    )
    assert outbox is not None and outbox.queue == "email" and outbox.task_name == "email.send"
    assert set(outbox.payload) == {"job_id", "delivery_id"}  # IDs only

    assert await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)) is None
    delivery = await _delivery(session, delivery_id)
    assert delivery.status == ES.SENT and delivery.sent_at is not None
    assert delivery.provider_message_id == f"<proposal-delivery-{delivery_id}@example.test>"
    assert (await _proposal(session, team)).status == ProposalStatus.SENT
    assert (await _job(session, job_id)).status == JobStatus.SUCCEEDED
    [message] = fake_smtp.sent
    assert message.attachment is not None
    assert message.recipient == DRAFT["recipient_email"] and message.subject == DRAFT["subject"]
    assert hashlib.sha256(message.attachment).hexdigest() == team.proposal.pdf_sha256
    assert message.attachment_name.endswith("-r1.pdf")

    # A duplicate Celery message changes nothing and never contacts SMTP again.
    assert await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)) is None
    assert len(fake_smtp.sent) == 1 and fake_smtp.connects == 1

    actions = set(await session.scalars(select(AuditEvent.action)))
    assert {
        "email.draft_saved",
        "proposal.submitted",
        "proposal.approved",
        "email.queued",
        "email.sent",
        "proposal.sent",
    } <= actions
    details = await session.scalar(
        select(AuditEvent.details).where(AuditEvent.action == "email.sent")
    )
    assert details == {"recipient": "c***@example.com"}


async def test_approval_view_shows_binding_links_and_history(
    client: AsyncClient, team: Team, query_counter: QueryCounter
) -> None:
    await approve_flow(client, team)
    query_counter.count = 0
    r = await client.get(
        f"/api/v1/proposals/{team.pid}/approval", headers=team.headers[Role.REVIEWER]
    )
    assert r.status_code == 200, r.text
    assert query_counter.count <= 8  # auth (2) + proposal, revision, artifacts, history, email
    view = r.json()
    assert view["proposal"]["status"] == "approved"
    assert view["binding"]["decision"] == "approved"
    assert view["binding"]["artifact_sha256"] == team.proposal.pdf_sha256
    assert view["binding"]["revision_hash"] == view["revision"]["content_hash"]
    assert view["binding"]["recipient_email"] == DRAFT["recipient_email"]
    assert view["pdf"]["sha256"] == team.proposal.pdf_sha256
    assert view["pdf"]["url_expires_in_seconds"] == 300 and "X-Amz-Signature" in view["pdf"]["url"]
    assert [p["page"] for p in view["previews"]] == [1]
    assert [e["decision"] for e in view["history"]] == ["approved", "submitted"]
    assert view["history"][0]["actor_name"] == "Approver"
    assert view["email"]["status"] == "approved"
    assert view["email_send_enabled"] is False


# --- refusals ------------------------------------------------------------------------------


@pytest.mark.usefixtures("send_enabled")
async def test_unapproved_send_is_refused(client: AsyncClient, team: Team) -> None:
    r = await draft(client, team.headers[Role.SALES], team.pid)
    delivery_id = r.json()["id"]
    assert (await send(client, team, delivery_id)).json()["error"][
        "code"
    ] == "proposal_not_approved"
    await client.post(
        f"/api/v1/proposals/{team.pid}/submit", json={}, headers=team.headers[Role.SALES]
    )
    r = await send(client, team, delivery_id, key="send-2")
    assert r.status_code == 409 and r.json()["error"]["code"] == "proposal_not_approved"


async def test_send_refused_while_sending_is_disabled(client: AsyncClient, team: Team) -> None:
    delivery_id = await approve_flow(client, team)
    r = await send(client, team, delivery_id)
    assert r.status_code == 409 and r.json()["error"]["code"] == "email_sending_disabled"


@pytest.mark.usefixtures("send_enabled")
async def test_send_requires_idempotency_key(client: AsyncClient, team: Team) -> None:
    delivery_id = await approve_flow(client, team)
    r = await send(client, team, delivery_id, key=None)
    assert r.status_code == 428 and r.json()["error"]["code"] == "idempotency_key_required"


@pytest.mark.usefixtures("send_enabled")
async def test_edit_after_approval_invalidates_it_and_blocks_sending(
    client: AsyncClient, session: AsyncSession, team: Team
) -> None:
    delivery_id = await approve_flow(client, team)
    await revise(session, uuid.UUID(team.pid), team.members[Role.SALES].user_id)

    assert (await _proposal(session, team)).status == ProposalStatus.DRAFT
    assert (await _delivery(session, delivery_id)).status == ES.CANCELLED
    r = await send(client, team, delivery_id)
    assert r.status_code == 409 and r.json()["error"]["code"] == "proposal_not_approved"
    view = (
        await client.get(f"/api/v1/proposals/{team.pid}/approval", headers=team.headers[Role.SALES])
    ).json()
    assert view["binding"] is None and view["history"][0]["decision"] == "invalidated"
    assert view["revision"]["number"] == 2


@pytest.mark.usefixtures("send_enabled")
async def test_revision_added_without_invalidation_is_still_refused(
    client: AsyncClient, session: AsyncSession, team: Team
) -> None:
    """Defence in depth: even if a writer forgot `on_new_revision`, send re-checks the hash."""
    delivery_id = await approve_flow(client, team)
    proposal = await _proposal(session, team)
    session.add(
        ProposalRevision(
            workspace_id=team.workspace_id,
            proposal_id=proposal.id,
            number=2,
            content={"edited": True},
            content_hash="f" * 64,
        )
    )
    proposal.current_revision_number = 2
    await session.commit()
    r = await send(client, team, delivery_id)
    assert r.status_code == 409 and r.json()["error"]["code"] == "revision_changed"


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("recipient_email", "someone.else@example.com"),
        ("subject", "Different subject"),
        ("body", "A different message"),
    ],
)
@pytest.mark.usefixtures("send_enabled")
async def test_email_changed_after_approval_is_refused(
    client: AsyncClient, session: AsyncSession, team: Team, column: str, value: str
) -> None:
    delivery_id = await approve_flow(client, team)
    values: dict[str, str] = {column: value}
    if column == "body":  # a consistent tamper: body and its hash both changed
        values["body_sha256"] = hashlib.sha256(value.encode()).hexdigest()
    await session.execute(
        update(EmailDelivery).where(EmailDelivery.id == uuid.UUID(delivery_id)).values(**values)
    )
    await session.commit()
    r = await send(client, team, delivery_id)
    assert r.status_code == 409 and r.json()["error"]["code"] == "email_changed"


@pytest.mark.usefixtures("send_enabled")
async def test_draft_is_locked_once_submitted(client: AsyncClient, team: Team) -> None:
    await draft(client, team.headers[Role.SALES], team.pid)
    await client.post(
        f"/api/v1/proposals/{team.pid}/submit", json={}, headers=team.headers[Role.SALES]
    )
    r = await draft(client, team.headers[Role.SALES], team.pid, subject="Changed")
    assert r.status_code == 409 and r.json()["error"]["code"] == "email_locked"


@pytest.mark.usefixtures("send_enabled")
async def test_modified_artifact_bytes_are_refused(client: AsyncClient, team: Team) -> None:
    delivery_id = await approve_flow(client, team)
    storage = get_storage()
    await storage.put_bytes(
        storage.artifacts, team.proposal.pdf_key, b"%PDF-1.7 tampered", "application/pdf"
    )
    r = await send(client, team, delivery_id)
    assert r.status_code == 409 and r.json()["error"]["code"] == "artifact_checksum_mismatch"


async def test_approval_rechecks_artifact_bytes(client: AsyncClient, team: Team) -> None:
    await draft(client, team.headers[Role.SALES], team.pid)
    await client.post(
        f"/api/v1/proposals/{team.pid}/submit", json={}, headers=team.headers[Role.SALES]
    )
    storage = get_storage()
    await storage.put_bytes(storage.artifacts, team.proposal.pdf_key, b"%PDF-x", "application/pdf")
    r = await client.post(
        f"/api/v1/proposals/{team.pid}/approve", json={}, headers=team.headers[Role.APPROVER]
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "artifact_checksum_mismatch"


@pytest.mark.usefixtures("send_enabled")
async def test_worker_rechecks_artifact_before_sending(
    client: AsyncClient, session: AsyncSession, team: Team, fake_smtp: FakeEmailProvider
) -> None:
    delivery_id, job_id = await _queued(client, team)
    storage = get_storage()
    await storage.put_bytes(storage.artifacts, team.proposal.pdf_key, b"%PDF-x", "application/pdf")
    assert await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)) is None
    delivery = await _delivery(session, delivery_id)
    assert delivery.status == ES.CANCELLED
    assert delivery.safe_error_code == "artifact_checksum_mismatch"
    assert fake_smtp.connects == 0
    job = await _job(session, job_id)
    assert job.status == JobStatus.FAILED and job.safe_error_code == "artifact_checksum_mismatch"


@pytest.mark.parametrize("second_person", [True, False])
async def test_self_approval(
    client: AsyncClient,
    team: Team,
    monkeypatch: pytest.MonkeyPatch,
    second_person: bool,
) -> None:
    monkeypatch.setattr(get_settings(), "approval_requires_second_person", second_person)
    admin = team.headers[Role.ADMIN]
    await draft(client, admin, team.pid)
    assert (
        await client.post(f"/api/v1/proposals/{team.pid}/submit", json={}, headers=admin)
    ).status_code == 200
    r = await client.post(f"/api/v1/proposals/{team.pid}/approve", json={}, headers=admin)
    if second_person:
        assert r.status_code == 403 and r.json()["error"]["code"] == "self_approval_forbidden"
    else:
        assert r.status_code == 200


async def test_submit_requires_pdf_and_draft(
    client: AsyncClient, session: AsyncSession, team: Team
) -> None:
    sales = team.headers[Role.SALES]
    r = await client.post(f"/api/v1/proposals/{team.pid}/submit", json={}, headers=sales)
    assert r.status_code == 409 and r.json()["error"]["code"] == "email_draft_missing"
    bare = await create_proposal(session, team.workspace_id, with_revision=False)
    r = await draft(client, sales, bare.proposal_id)
    assert r.status_code == 409 and r.json()["error"]["code"] == "revision_missing"
    await session.execute(
        update(ProposalArtifact)
        .where(ProposalArtifact.revision_id == uuid.UUID(team.proposal.revision_id))
        .values(kind="pptx")
    )
    await session.commit()
    await draft(client, sales, team.pid)
    r = await client.post(f"/api/v1/proposals/{team.pid}/submit", json={}, headers=sales)
    assert r.status_code == 409 and r.json()["error"]["code"] == "artifact_missing"


async def test_reject_then_resubmit(client: AsyncClient, session: AsyncSession, team: Team) -> None:
    sales, approver = team.headers[Role.SALES], team.headers[Role.APPROVER]
    first = (await draft(client, sales, team.pid)).json()["id"]
    await client.post(f"/api/v1/proposals/{team.pid}/submit", json={}, headers=sales)
    r = await client.post(
        f"/api/v1/proposals/{team.pid}/reject", json={"comment": "Fix pricing"}, headers=approver
    )
    assert r.status_code == 200 and r.json()["decision"] == "rejected"
    assert (await _proposal(session, team)).status == ProposalStatus.REJECTED
    assert (await _delivery(session, first)).status == ES.CANCELLED
    # Approving or rejecting again is a wrong transition.
    r = await client.post(f"/api/v1/proposals/{team.pid}/approve", json={}, headers=approver)
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_pending_approval"

    second = (await draft(client, sales, team.pid, subject="Revised proposal")).json()["id"]
    assert second != first
    r = await client.post(f"/api/v1/proposals/{team.pid}/submit", json={}, headers=sales)
    assert r.status_code == 200
    r = await client.post(f"/api/v1/proposals/{team.pid}/approve", json={}, headers=approver)
    assert r.status_code == 200 and r.json()["subject"] == "Revised proposal"


async def test_cancelling_an_approved_email_voids_the_approval(
    client: AsyncClient, session: AsyncSession, team: Team
) -> None:
    delivery_id = await approve_flow(client, team)
    r = await client.post(
        f"/api/v1/proposals/{team.pid}/email-deliveries/{delivery_id}/cancel",
        headers=team.headers[Role.SALES],
    )
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert (await _proposal(session, team)).status == ProposalStatus.DRAFT
    last = await session.scalar(
        select(ApprovalEvent.decision).order_by(ApprovalEvent.created_at.desc()).limit(1)
    )
    assert last == ApprovalDecision.INVALIDATED
    r = await client.post(
        f"/api/v1/proposals/{team.pid}/email-deliveries/{delivery_id}/cancel",
        headers=team.headers[Role.SALES],
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_email_transition"


async def test_list_and_get_deliveries(client: AsyncClient, team: Team) -> None:
    sales = team.headers[Role.SALES]
    first = (await draft(client, sales, team.pid)).json()["id"]
    await client.post(
        f"/api/v1/proposals/{team.pid}/email-deliveries/{first}/cancel", headers=sales
    )
    second = (await draft(client, sales, team.pid)).json()["id"]
    r = await client.get(f"/api/v1/proposals/{team.pid}/email-deliveries?limit=1", headers=sales)
    page = r.json()
    assert [d["id"] for d in page["items"]] == [second] and page["next_cursor"]
    r = await client.get(
        f"/api/v1/proposals/{team.pid}/email-deliveries?limit=1&cursor={page['next_cursor']}",
        headers=sales,
    )
    assert [d["id"] for d in r.json()["items"]] == [first] and r.json()["next_cursor"] is None
    r = await client.get(
        f"/api/v1/proposals/{team.pid}/email-deliveries?cursor=garbage", headers=sales
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_cursor"
    r = await client.get(f"/api/v1/proposals/{team.pid}/email-deliveries/{second}", headers=sales)
    assert r.status_code == 200 and r.json()["status"] == "draft"


# --- duplicates ----------------------------------------------------------------------------


@pytest.mark.usefixtures("send_enabled")
async def test_duplicate_send_is_prevented(
    client: AsyncClient, session: AsyncSession, team: Team
) -> None:
    delivery_id, job_id = await _queued(client, team)
    replay = await send(client, team, delivery_id)  # same key: stored response
    assert replay.status_code == 202 and replay.json()["job_id"] == job_id
    other = await send(client, team, delivery_id, key="send-other")
    assert other.status_code == 409 and other.json()["error"]["code"] == "email_not_approved"
    assert await session.scalar(select(func.count()).select_from(Job)) == 1

    # The database refuses a second delivery for the same approval, whatever the code does.
    original = await _delivery(session, delivery_id)
    session.add(
        EmailDelivery(
            workspace_id=original.workspace_id,
            proposal_id=original.proposal_id,
            revision_id=original.revision_id,
            approval_event_id=original.approval_event_id,
            status=ES.QUEUED,
            recipient_email=original.recipient_email,
            subject=original.subject,
            body=original.body,
            body_sha256=original.body_sha256,
            artifact_sha256=original.artifact_sha256,
            idempotency_key="another",
        )
    )
    with pytest.raises(IntegrityError, match="uq_email_deliveries_send_per_approval"):
        await session.commit()
    await session.rollback()


# --- worker outcomes -----------------------------------------------------------------------


@pytest.mark.parametrize("job_state", [JobStatus.RUNNING, JobStatus.QUEUED])
@pytest.mark.usefixtures("send_enabled")
async def test_crash_during_sending_goes_to_review_without_resend(
    client: AsyncClient,
    session: AsyncSession,
    team: Team,
    fake_smtp: FakeEmailProvider,
    job_state: JobStatus,
) -> None:
    """RUNNING: the worker died mid-send and the message was redelivered. QUEUED: the attempt
    raised after `sending` was persisted and was retried. Either way: review, no SMTP call."""
    delivery_id, job_id = await _queued(client, team)
    await session.execute(
        update(EmailDelivery)
        .where(EmailDelivery.id == uuid.UUID(delivery_id))
        .values(status="sending")
    )
    await session.execute(update(Job).where(Job.id == uuid.UUID(job_id)).values(status=job_state))
    await session.commit()

    assert await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)) is None
    delivery = await _delivery(session, delivery_id)
    assert (
        delivery.status == ES.NEEDS_REVIEW and delivery.safe_error_code == "email_outcome_unknown"
    )
    assert fake_smtp.connects == 0 and fake_smtp.sent == []
    job = await _job(session, job_id)
    assert job.status == JobStatus.FAILED and job.safe_error_code == "email_outcome_unknown"
    assert (await _proposal(session, team)).status == ProposalStatus.APPROVED
    # The approval cannot be sent again by another delivery while it is under review.
    assert (await send(client, team, delivery_id, key="again")).status_code == 409


@pytest.mark.usefixtures("send_enabled")
async def test_crash_before_sending_is_retried_and_sent_once(
    client: AsyncClient, session: AsyncSession, team: Team, fake_smtp: FakeEmailProvider
) -> None:
    delivery_id, job_id = await _queued(client, team)
    await session.execute(update(Job).where(Job.id == uuid.UUID(job_id)).values(status="running"))
    await session.commit()
    assert await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)) is None
    assert (await _delivery(session, delivery_id)).status == ES.SENT
    assert len(fake_smtp.sent) == 1


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (EmailRejectedError("smtp_rejected", 550), ES.FAILED, "smtp_rejected"),
        (EmailRejectedError("smtp_recipient_refused"), ES.FAILED, "smtp_recipient_refused"),
        (
            EmailOutcomeUnknownError("SMTPServerDisconnected"),
            ES.NEEDS_REVIEW,
            "email_outcome_unknown",
        ),
    ],
)
@pytest.mark.usefixtures("send_enabled")
async def test_smtp_outcomes(
    client: AsyncClient,
    session: AsyncSession,
    team: Team,
    fake_smtp: FakeEmailProvider,
    error: Exception,
    status: EmailDeliveryStatus,
    code: str,
) -> None:
    fake_smtp.send_errors.append(error)
    delivery_id, job_id = await _queued(client, team)
    assert await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)) is None  # no retry
    delivery = await _delivery(session, delivery_id)
    assert delivery.status == status and delivery.safe_error_code == code
    assert delivery.attempted_at is not None and delivery.sent_at is None
    assert len(fake_smtp.sent) == 1
    job = await _job(session, job_id)
    assert job.status == JobStatus.FAILED and job.safe_error_code == code
    assert (await _proposal(session, team)).status == ProposalStatus.APPROVED


@pytest.mark.usefixtures("send_enabled")
async def test_transient_connect_error_retries_before_sending(
    client: AsyncClient, session: AsyncSession, team: Team, fake_smtp: FakeEmailProvider
) -> None:
    fake_smtp.connect_errors += [EmailUnavailableError("smtp_unavailable")] * 2
    delivery_id, job_id = await _queued(client, team)
    for retry in (1, 2):
        assert await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)) is not None
        assert (await _delivery(session, delivery_id)).status == ES.QUEUED  # never `sending`
        assert (await _job(session, job_id)).retry_count == retry
    assert await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)) is None
    assert (await _delivery(session, delivery_id)).status == ES.SENT
    assert fake_smtp.connects == 3 and len(fake_smtp.sent) == 1


@pytest.mark.usefixtures("send_enabled")
async def test_transient_errors_are_bounded(
    client: AsyncClient, session: AsyncSession, team: Team, fake_smtp: FakeEmailProvider
) -> None:
    fake_smtp.connect_errors += [EmailUnavailableError("smtp_unavailable")] * 10
    delivery_id, job_id = await _queued(client, team)
    delays = [await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)) for _ in range(5)]
    assert delays.count(None) == 2  # 3 retries, then final failure, then a skipped duplicate
    assert fake_smtp.connects == 4 and fake_smtp.sent == []
    delivery = await _delivery(session, delivery_id)
    assert delivery.status == ES.CANCELLED and delivery.safe_error_code == "smtp_unavailable"
    assert (await _job(session, job_id)).status == JobStatus.FAILED


@pytest.mark.usefixtures("send_enabled")
async def test_worker_refuses_if_proposal_edited_after_queueing(
    client: AsyncClient, session: AsyncSession, team: Team, fake_smtp: FakeEmailProvider
) -> None:
    delivery_id, job_id = await _queued(client, team)
    await revise(session, uuid.UUID(team.pid))
    assert await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id)) is None
    delivery = await _delivery(session, delivery_id)
    assert delivery.status == ES.CANCELLED and fake_smtp.connects == 0


@pytest.mark.parametrize(("delivered", "final"), [(True, ES.SENT), (False, ES.FAILED)])
@pytest.mark.usefixtures("send_enabled")
async def test_review_is_resolved_by_a_person_without_resending(
    client: AsyncClient,
    session: AsyncSession,
    team: Team,
    fake_smtp: FakeEmailProvider,
    delivered: bool,
    final: ES,
) -> None:
    delivery_id, job_id = await _queued(client, team)
    url = f"/api/v1/proposals/{team.pid}/email-deliveries/{delivery_id}/resolve-review"
    body = {"delivered": delivered, "note": "Checked the provider log"}
    early = await client.post(url, json=body, headers=team.headers[Role.APPROVER])
    assert early.status_code == 409 and early.json()["error"]["code"] == "not_in_review"

    await session.execute(
        update(EmailDelivery)
        .where(EmailDelivery.id == uuid.UUID(delivery_id))
        .values(status="sending")
    )
    await session.execute(
        update(Job).where(Job.id == uuid.UUID(job_id)).values(status=JobStatus.RUNNING)
    )
    await session.commit()
    await attempt(uuid.UUID(job_id), uuid.UUID(delivery_id))

    assert (await client.post(url, json=body, headers=team.headers[Role.SALES])).status_code == 403
    r = await client.post(url, json=body, headers=team.headers[Role.APPROVER])
    assert r.status_code == 200 and r.json()["status"] == final.value
    assert fake_smtp.connects == 0  # resolution never sends
    expected = ProposalStatus.SENT if delivered else ProposalStatus.APPROVED
    assert (await _proposal(session, team)).status == expected
    again = await client.post(url, json=body, headers=team.headers[Role.APPROVER])
    assert again.status_code == 409
