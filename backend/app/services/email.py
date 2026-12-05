"""Approval-gated email delivery (spec 10, ADR 0011).

Safety invariant: SMTP is contacted only after the single `queued -> sending` transition has been
committed under a row lock, and that transition can happen once per delivery. A delivery found in
`sending` again (worker crash, redelivery, lost result) goes to `needs_review`, never to a resend.
"""

import hashlib
import uuid
from typing import Any

import structlog
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, NotFoundError, PreconditionRequiredError
from app.core.principal import Principal
from app.models.jobs import Job, JobStatus
from app.models.proposals import (
    ApprovalDecision,
    ApprovalEvent,
    EmailDelivery,
    Proposal,
    ProposalStatus,
)
from app.models.prospects import Prospect, ProspectStatus
from app.providers.email import (
    EmailOutcomeUnknownError,
    EmailProvider,
    EmailRejectedError,
    EmailUnavailableError,
    OutgoingEmail,
    mask_email,
    message_id_for,
)
from app.providers.storage import get_storage, safe_filename
from app.repositories import approval as repo
from app.schemas.approval import EmailDraftIn, EmailSendAccepted
from app.services import audit, email_state, jobs, proposal_state
from app.services import prospects as prospect_service
from app.services.approval import (
    ApprovalCheckError,
    binding_problem,
    invalidate,
    load_proposal,
    require_current_revision,
    sha256_text,
    stored_sha256,
)
from app.services.email_state import EmailDeliveryStatus as S
from app.services.idempotency import run_idempotent
from app.workers.base import PermanentJobError, TransientJobError

log = structlog.get_logger("email")
SEND_TASK = "email.send"
SEND_MAX_RETRIES = 3

_MESSAGES = {
    "email_sending_disabled": "Email sending is disabled on this installation",
    "proposal_not_approved": "The proposal is not approved",
    "email_not_approved": "This email has not been approved for sending",
    "approval_missing": "No approval was found for this proposal",
    "revision_changed": "The proposal changed after approval; submit it again",
    "artifact_missing": "The approved PDF is missing",
    "artifact_checksum_mismatch": "The PDF no longer matches the approved file",
    "email_changed": "The recipient, subject or message changed after approval",
}


def _refuse(code: str) -> ApprovalCheckError:
    return ApprovalCheckError(_MESSAGES.get(code, "The email cannot be sent"), code=code)


def check_recipient_domain(address: str) -> None:
    allowed = {
        d.strip().lower()
        for d in get_settings().email_recipient_domain_allowlist.split(",")
        if d.strip()
    }
    if allowed and address.rpartition("@")[2].lower() not in allowed:
        raise AppError(
            "Recipients in this domain are not allowed", code="recipient_domain_not_allowed"
        )


# --- drafts and cancellation ---------------------------------------------------------------


async def save_draft(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID, data: EmailDraftIn
) -> EmailDelivery:
    """Creates the proposal's draft email or replaces its fields. Locked after submission."""
    check_recipient_domain(data.recipient_email)
    proposal = await load_proposal(session, principal, proposal_id, lock=True)
    if proposal.status in (ProposalStatus.SENT, ProposalStatus.ARCHIVED):
        raise ConflictError(
            "Create a new revision before drafting another email", code="proposal_closed"
        )
    revision = await require_current_revision(session, proposal)
    delivery = await repo.open_delivery(session, principal.workspace_id, proposal.id, lock=True)
    if delivery is not None and delivery.status != S.DRAFT:
        raise ConflictError(
            "The email is locked while in approval; cancel it to make changes", code="email_locked"
        )
    if delivery is None:
        pdf = await repo.pdf_artifact(session, principal.workspace_id, revision.id)
        delivery_id = uuid.uuid4()
        delivery = EmailDelivery(
            id=delivery_id,
            workspace_id=principal.workspace_id,
            proposal_id=proposal.id,
            status=S.DRAFT,
            artifact_sha256=pdf.sha256 if pdf else "",
            idempotency_key=f"delivery:{delivery_id}",
            requested_by=principal.user_id,
        )
        session.add(delivery)
    delivery.revision_id = revision.id
    delivery.recipient_email = data.recipient_email
    delivery.subject = data.subject
    delivery.body = data.body
    delivery.body_sha256 = sha256_text(data.body)
    audit.record(
        session,
        principal=principal,
        action="email.draft_saved",
        entity_type="email_delivery",
        entity_id=delivery.id,
        prospect_id=proposal.prospect_id,
    )
    await session.commit()
    await session.refresh(delivery)  # server-generated timestamps
    return delivery


async def get_delivery_or_404(
    session: AsyncSession,
    principal: Principal,
    proposal_id: uuid.UUID,
    delivery_id: uuid.UUID,
    *,
    lock: bool = False,
) -> EmailDelivery:
    delivery = await repo.get_delivery(
        session, principal.workspace_id, proposal_id, delivery_id, lock=lock
    )
    if delivery is None:
        raise NotFoundError("Email not found")
    return delivery


async def cancel(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID, delivery_id: uuid.UUID
) -> EmailDelivery:
    proposal = await load_proposal(session, principal, proposal_id, lock=True)
    delivery = await get_delivery_or_404(session, principal, proposal_id, delivery_id, lock=True)
    previous = delivery.status
    email_state.transition(delivery, S.CANCELLED)
    if previous in (S.APPROVAL_PENDING, S.APPROVED) and proposal.status in (
        ProposalStatus.APPROVAL_PENDING,
        ProposalStatus.APPROVED,
    ):
        # The approval covered this exact email; without it the approval is void.
        revision = await require_current_revision(session, proposal)
        invalidate(session, proposal, revision, principal, "Email cancelled")
    audit.record(
        session,
        principal=principal,
        action="email.cancelled",
        entity_type="email_delivery",
        entity_id=delivery.id,
        prospect_id=proposal.prospect_id,
        details={"previous_status": previous.value},
    )
    await session.commit()
    await session.refresh(delivery)  # server-generated timestamps
    return delivery


async def _record_proposal_sent(
    session: AsyncSession,
    delivery: EmailDelivery,
    *,
    actor_type: str,
    principal: Principal | None = None,
) -> None:
    """The proposal becomes `sent` and the lead advances, in the caller's transaction."""
    prop = await session.get_one(
        Proposal, delivery.proposal_id, with_for_update=True, populate_existing=True
    )
    if prop.status != ProposalStatus.APPROVED:
        return
    proposal_state.transition(prop, ProposalStatus.SENT)
    lead = await session.get(
        Prospect, prop.prospect_id, with_for_update=True, populate_existing=True
    )
    if lead is not None and lead.workspace_id == prop.workspace_id:
        prospect_service.advance_status(lead, ProspectStatus.PROPOSAL_SENT)
    audit.record(
        session,
        principal=principal,
        action="proposal.sent",
        entity_type="proposal",
        entity_id=prop.id,
        workspace_id=prop.workspace_id,
        prospect_id=prop.prospect_id,
        actor_type=actor_type,
        details={"delivery_id": str(delivery.id)},
    )


async def resolve_review(
    session: AsyncSession,
    principal: Principal,
    proposal_id: uuid.UUID,
    delivery_id: uuid.UUID,
    delivered: bool,
    note: str,
) -> EmailDelivery:
    """A person records the outcome of a delivery whose result was unknown (worker crashed
    mid-send), after checking the mailbox or the SMTP provider. Never resends."""
    await load_proposal(session, principal, proposal_id, lock=True)
    delivery = await get_delivery_or_404(session, principal, proposal_id, delivery_id, lock=True)
    if delivery.status != S.NEEDS_REVIEW:
        raise ConflictError("Only emails awaiting review can be resolved", code="not_in_review")
    email_state.transition(delivery, S.SENT if delivered else S.FAILED)
    if delivered:
        await _record_proposal_sent(session, delivery, actor_type="user", principal=principal)
    else:
        delivery.safe_error_code = "not_delivered_confirmed"
    audit.record(
        session,
        principal=principal,
        action="email.review_resolved",
        entity_type="email_delivery",
        entity_id=delivery.id,
        details={"delivered": delivered, "note": note},
    )
    await session.commit()
    await session.refresh(delivery)
    return delivery


# --- verification shared by the send request and the worker -------------------------------


async def send_problem(
    session: AsyncSession,
    proposal: Proposal,
    delivery: EmailDelivery,
    stored_sha: str | None,
    *,
    expected: S,
) -> tuple[str | None, ApprovalEvent | None]:
    """Re-verifies everything an approval binds. Returns (safe error code, approval event)."""
    if proposal.status != ProposalStatus.APPROVED:
        return "proposal_not_approved", None
    if delivery.status != expected:
        return "email_not_approved", None
    event = await repo.latest_event(session, proposal.workspace_id, proposal.id)
    if event is None or event.decision != ApprovalDecision.APPROVED:
        return "approval_missing", None
    revision = await repo.current_revision(session, proposal)
    if revision is None or (event.revision_id, event.revision_hash) != (
        revision.id,
        revision.content_hash,
    ):
        return "revision_changed", event
    pdf = await repo.pdf_artifact(session, proposal.workspace_id, revision.id)
    if pdf is None:
        return "artifact_missing", event
    return binding_problem(
        event, revision=revision, pdf=pdf, stored_sha=stored_sha, delivery=delivery
    ), event


async def request_send(
    session: AsyncSession,
    principal: Principal,
    proposal_id: uuid.UUID,
    delivery_id: uuid.UUID,
    idempotency_key: str | None,
) -> EmailSendAccepted:
    if not idempotency_key:
        raise PreconditionRequiredError(
            "Idempotency-Key header is required to send", code="idempotency_key_required"
        )
    await load_proposal(session, principal, proposal_id)
    delivery = await get_delivery_or_404(session, principal, proposal_id, delivery_id)
    if not get_settings().email_send_enabled:
        raise _refuse("email_sending_disabled")
    # Checksum from storage first, with no transaction or lock held.
    pdf = await repo.pdf_artifact(session, principal.workspace_id, delivery.revision_id)
    if pdf is None:
        raise _refuse("artifact_missing")
    await session.commit()
    stored = await stored_sha256(pdf)

    async def action() -> EmailSendAccepted:
        proposal = await load_proposal(session, principal, proposal_id, lock=True)
        locked = await get_delivery_or_404(session, principal, proposal_id, delivery_id, lock=True)
        code, event = await send_problem(session, proposal, locked, stored, expected=S.APPROVED)
        if code is not None or event is None:
            log.warning("email_send_refused", delivery_id=str(delivery_id), code=code)
            raise _refuse(code or "approval_missing")
        email_state.transition(locked, S.QUEUED)
        locked.approval_event_id = event.id
        job = jobs.create_job(
            session,
            workspace_id=principal.workspace_id,
            job_type=SEND_TASK,
            task_name=SEND_TASK,
            queue="email",
            prospect_id=proposal.prospect_id,
            entity_id=locked.id,
            created_by=principal.user_id,
            payload={"delivery_id": str(locked.id)},
            max_retries=SEND_MAX_RETRIES,
        )
        audit.record(
            session,
            principal=principal,
            action="email.queued",
            entity_type="email_delivery",
            entity_id=locked.id,
            prospect_id=proposal.prospect_id,
            details={"approval_event_id": str(event.id), "job_id": str(job.id)},
        )
        return EmailSendAccepted(job_id=job.id, status=job.status, delivery_id=locked.id)

    return await run_idempotent(
        session,
        principal,
        scope=f"email.send:{delivery_id}",
        key=idempotency_key,
        body={"delivery_id": str(delivery_id)},
        response_model=EmailSendAccepted,
        action=action,
    )


# --- worker side ---------------------------------------------------------------------------


def _system_audit(
    session: AsyncSession, delivery: EmailDelivery, action: str, **details: Any
) -> None:
    audit.record(
        session,
        action=action,
        entity_type="email_delivery",
        entity_id=delivery.id,
        workspace_id=delivery.workspace_id,
        actor_type="worker",
        details=details,
    )


async def _lock_delivery(session: AsyncSession, delivery_id: uuid.UUID) -> EmailDelivery | None:
    return await session.get(
        EmailDelivery, delivery_id, with_for_update=True, populate_existing=True
    )


def _mark_needs_review(session: AsyncSession, delivery: EmailDelivery) -> None:
    email_state.transition(delivery, S.NEEDS_REVIEW)
    delivery.safe_error_code = "email_outcome_unknown"
    _system_audit(session, delivery, "email.needs_review", code="email_outcome_unknown")
    log.warning("email_needs_review", delivery_id=str(delivery.id))


async def _cancel_queued(
    sm: async_sessionmaker[AsyncSession], delivery_id: uuid.UUID, code: str
) -> PermanentJobError:
    async with sm() as session:
        delivery = await _lock_delivery(session, delivery_id)
        if delivery is not None and delivery.status == S.QUEUED:
            email_state.transition(delivery, S.CANCELLED)
            delivery.safe_error_code = code
            _system_audit(session, delivery, "email.cancelled", code=code)
            await session.commit()
    log.warning("email_not_sent", delivery_id=str(delivery_id), code=code)
    return PermanentJobError(code, _MESSAGES.get(code, "The email was not sent"))


async def recover_interrupted_attempt(
    sm: async_sessionmaker[AsyncSession], job_id: uuid.UUID, delivery_id: uuid.UUID
) -> None:
    """Called before each attempt. A job still `running` on (re)delivery means the previous worker
    died mid-attempt (acks_late + reject_on_worker_lost). If it had started sending, the outcome
    is unknown: review, never resend. Otherwise nothing reached SMTP and a retry is safe."""
    async with sm() as session:
        job = await session.get(Job, job_id, with_for_update=True)
        if job is None or job.status != JobStatus.RUNNING:
            return
        delivery = await _lock_delivery(session, delivery_id)
        if delivery is not None and delivery.status == S.SENDING:
            _mark_needs_review(session, delivery)
            jobs.transition(job, JobStatus.FAILED)
            job.safe_error_code = "email_outcome_unknown"
            job.safe_error_message = "Delivery outcome unknown; sent to review, not resent"
        else:
            jobs.transition(job, JobStatus.QUEUED)
            job.retry_count += 1
        await session.commit()


async def deliver(
    sm: async_sessionmaker[AsyncSession],
    job_id: uuid.UUID,
    delivery_id: uuid.UUID,
    provider: EmailProvider,
) -> dict[str, Any]:
    settings = get_settings()
    # 1. Re-read state and re-verify every binding against the database.
    async with sm() as session:
        delivery = await _lock_delivery(session, delivery_id)
        if delivery is None:
            raise PermanentJobError("not_found", "Email not found")
        if delivery.status == S.SENDING:
            _mark_needs_review(session, delivery)
            await session.commit()
            raise PermanentJobError(
                "email_outcome_unknown", "Delivery outcome unknown; sent to review, not resent"
            )
        if delivery.status != S.QUEUED:
            return {"status": delivery.status.value}  # duplicate message: already handled
        job = await session.get(Job, job_id)
        last_attempt = job is None or job.retry_count >= job.max_retries
        proposal = await session.get_one(Proposal, delivery.proposal_id)
        code: str | None = None if settings.email_send_enabled else "email_sending_disabled"
        if code is None:
            code, event = await send_problem(session, proposal, delivery, None, expected=S.QUEUED)
            if code is None and (event is None or event.id != delivery.approval_event_id):
                code = "approval_missing"
        revision = await repo.current_revision(session, proposal)
        pdf = (
            await repo.pdf_artifact(session, proposal.workspace_id, revision.id)
            if revision
            else None
        )
        if code is None and (revision is None or pdf is None):
            code = "artifact_missing"
        await session.commit()
    if code is not None or revision is None or pdf is None:
        raise await _cancel_queued(sm, delivery_id, code or "artifact_missing")

    # 2. Re-read the approved PDF and check its checksum (no transaction held).
    storage = get_storage()
    try:
        data = await storage.get_bytes(
            storage.artifacts, pdf.object_key, settings.email_max_attachment_bytes
        )
    except (ClientError, ValueError):
        raise await _cancel_queued(sm, delivery_id, "artifact_missing") from None
    except BotoCoreError:
        if last_attempt:
            raise await _cancel_queued(sm, delivery_id, "storage_unavailable") from None
        raise TransientJobError("storage_unavailable") from None
    if hashlib.sha256(data).hexdigest() != delivery.artifact_sha256:
        raise await _cancel_queued(sm, delivery_id, "artifact_checksum_mismatch")

    # 3. Connect. A failure here provably sent nothing, so it may be retried (bounded).
    try:
        connection = await provider.connect()
    except EmailUnavailableError as exc:
        if last_attempt:
            raise await _cancel_queued(sm, delivery_id, exc.code) from None
        raise TransientJobError(exc.code) from None
    except EmailRejectedError as exc:
        raise await _cancel_queued(sm, delivery_id, exc.code) from None

    outcome: S
    error_code: str | None = None
    message_id: str | None = None
    try:
        # 4. Persist `sending` before handing anything to SMTP.
        async with sm() as session:
            locked = await _lock_delivery(session, delivery_id)
            if locked is None or locked.status != S.QUEUED:
                return {"status": locked.status.value if locked else "missing"}
            email_state.transition(locked, S.SENDING)
            await session.commit()
        email = OutgoingEmail(
            message_id=message_id_for(settings, delivery_id),
            recipient=delivery.recipient_email,
            subject=delivery.subject,
            body=delivery.body,
            attachment_name=safe_filename(f"{proposal.title}-r{revision.number}.pdf"),
            attachment=data,
        )
        # 5. Send. Only a definite SMTP reply counts as failed; anything else needs review.
        try:
            message_id = await connection.send(email)
            outcome = S.SENT
        except EmailRejectedError as exc:
            outcome, error_code = S.FAILED, exc.code
        except EmailOutcomeUnknownError:
            outcome, error_code = S.NEEDS_REVIEW, "email_outcome_unknown"
    finally:
        await connection.close()

    # 6. Record the outcome.
    async with sm() as session:
        locked = await _lock_delivery(session, delivery_id)
        if locked is None:
            raise PermanentJobError("not_found", "Email not found")
        if locked.status != S.SENDING:
            # Another attempt already flagged it for review; keep that, record what happened.
            locked.provider_message_id = message_id
            _system_audit(session, locked, "email.outcome_recorded", outcome=outcome.value)
            await session.commit()
            return {"status": locked.status.value}
        if outcome == S.NEEDS_REVIEW:
            _mark_needs_review(session, locked)
        else:
            email_state.transition(locked, outcome)
            locked.safe_error_code = error_code
            locked.provider_message_id = message_id
        if outcome == S.SENT:
            await _record_proposal_sent(session, locked, actor_type="worker")
            _system_audit(
                session, locked, "email.sent", recipient=mask_email(locked.recipient_email)
            )
        elif outcome == S.FAILED:
            _system_audit(session, locked, "email.failed", code=error_code)
        await session.commit()
    log.info(
        "email_delivery_finished",
        delivery_id=str(delivery_id),
        status=outcome.value,
        code=error_code,
        recipient=mask_email(delivery.recipient_email),
    )
    if outcome != S.SENT:
        raise PermanentJobError(
            error_code or "email_failed",
            "The mail server rejected the message"
            if outcome == S.FAILED
            else "Delivery outcome unknown; sent to review, not resent",
        )
    return {"status": outcome.value, "delivery_id": str(delivery_id)}
