"""Submit, approve and reject a proposal revision (spec 10, ADR 0010).

An approval binds the exact revision hash, PDF checksum, recipient, subject and body hash. Proposal
state changes go through `proposal_state.transition` only. Storage is read with no transaction or
row lock held: the checksum is computed first, then rows are locked and everything re-verified.
"""

import hashlib
import uuid

import structlog
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, NotFoundError, PermissionDeniedError
from app.core.principal import Principal
from app.models.proposals import (
    ApprovalDecision,
    ApprovalEvent,
    EmailDelivery,
    Proposal,
    ProposalArtifact,
    ProposalRevision,
    ProposalStatus,
)
from app.providers.storage import get_storage
from app.repositories import approval as repo
from app.services import audit, email_state, proposal_state
from app.services.email_state import EmailDeliveryStatus

log = structlog.get_logger("approval")


class ApprovalCheckError(ConflictError):
    """A binding check failed; `code` says which one (safe to show)."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def stored_sha256(artifact: ProposalArtifact) -> str:
    """Re-reads the artifact bytes from storage. Call with no transaction or lock held."""
    storage = get_storage()
    try:
        data = await storage.get_bytes(
            storage.artifacts, artifact.object_key, get_settings().email_max_attachment_bytes
        )
    except ClientError as exc:
        raise ApprovalCheckError(
            "The proposal PDF is missing from storage", code="artifact_missing"
        ) from exc
    except ValueError as exc:
        raise ApprovalCheckError(
            "The proposal PDF is too large", code="artifact_too_large"
        ) from exc
    except BotoCoreError as exc:
        raise AppError("Storage is unavailable", code="storage_unavailable") from exc
    return hashlib.sha256(data).hexdigest()


async def load_proposal(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID, *, lock: bool = False
) -> Proposal:
    proposal = await repo.get_proposal(session, principal.workspace_id, proposal_id, lock=lock)
    if proposal is None:
        raise NotFoundError("Proposal not found")
    return proposal


async def require_current_revision(session: AsyncSession, proposal: Proposal) -> ProposalRevision:
    revision = await repo.current_revision(session, proposal)
    if revision is None:
        raise ApprovalCheckError("The proposal has no revision yet", code="revision_missing")
    return revision


async def require_pdf(session: AsyncSession, revision: ProposalRevision) -> ProposalArtifact:
    pdf = await repo.pdf_artifact(session, revision.workspace_id, revision.id)
    if pdf is None:
        raise ApprovalCheckError(
            "Render the proposal PDF for the current revision first", code="artifact_missing"
        )
    return pdf


def binding_problem(
    event: ApprovalEvent,
    *,
    revision: ProposalRevision,
    pdf: ProposalArtifact,
    stored_sha: str | None,
    delivery: EmailDelivery,
) -> str | None:
    """Returns the safe error code of the first binding that does not match, else None."""
    if event.revision_id != revision.id or event.revision_hash != revision.content_hash:
        return "revision_changed"
    if delivery.revision_id != revision.id:
        return "revision_changed"
    shas = {event.artifact_sha256, pdf.sha256, delivery.artifact_sha256}
    if stored_sha is not None:
        shas.add(stored_sha)
    if len(shas) != 1:
        return "artifact_checksum_mismatch"
    if (
        event.recipient_email != delivery.recipient_email
        or event.subject != delivery.subject
        or event.body_sha256 != delivery.body_sha256
        or delivery.body_sha256 != sha256_text(delivery.body)
    ):
        return "email_changed"
    return None


def _event(
    proposal: Proposal,
    revision: ProposalRevision,
    decision: ApprovalDecision,
    actor: Principal,
    *,
    artifact_sha256: str | None,
    delivery: EmailDelivery | None,
    comment: str | None,
) -> ApprovalEvent:
    return ApprovalEvent(
        id=uuid.uuid4(),
        workspace_id=proposal.workspace_id,
        proposal_id=proposal.id,
        revision_id=revision.id,
        decision=decision,
        actor_id=actor.user_id,
        revision_hash=revision.content_hash,
        artifact_sha256=artifact_sha256,
        recipient_email=delivery.recipient_email if delivery else None,
        subject=delivery.subject if delivery else None,
        body_sha256=delivery.body_sha256 if delivery else None,
        comment=comment,
    )


def invalidate(
    session: AsyncSession,
    proposal: Proposal,
    revision: ProposalRevision,
    actor: Principal,
    reason: str,
) -> None:
    """Withdraws a pending or granted approval (append-only event) and returns to draft."""
    session.add(
        _event(
            proposal,
            revision,
            ApprovalDecision.INVALIDATED,
            actor,
            artifact_sha256=None,
            delivery=None,
            comment=reason,
        )
    )
    proposal_state.transition(proposal, ProposalStatus.DRAFT)


async def submit(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID, comment: str | None
) -> ApprovalEvent:
    proposal = await load_proposal(session, principal, proposal_id, lock=True)
    revision = await require_current_revision(session, proposal)
    pdf = await require_pdf(session, revision)
    delivery = await repo.open_delivery(session, principal.workspace_id, proposal.id, lock=True)
    if delivery is None or delivery.status != EmailDeliveryStatus.DRAFT:
        raise ApprovalCheckError(
            "Save the email draft (recipient, subject and message) before submitting",
            code="email_draft_missing",
        )
    if proposal.status == ProposalStatus.APPROVED:
        # Re-submitting after a failed or cancelled send: the old approval no longer applies.
        invalidate(session, proposal, revision, principal, "Re-submitted for approval")
    elif proposal.status == ProposalStatus.REJECTED:
        proposal_state.transition(proposal, ProposalStatus.DRAFT)
    proposal_state.transition(proposal, ProposalStatus.APPROVAL_PENDING)

    delivery.revision_id = revision.id
    delivery.artifact_sha256 = pdf.sha256
    email_state.transition(delivery, EmailDeliveryStatus.APPROVAL_PENDING)
    event = _event(
        proposal,
        revision,
        ApprovalDecision.SUBMITTED,
        principal,
        artifact_sha256=pdf.sha256,
        delivery=delivery,
        comment=comment,
    )
    session.add(event)
    audit.record(
        session,
        principal=principal,
        action="proposal.submitted",
        entity_type="proposal",
        entity_id=proposal.id,
        prospect_id=proposal.prospect_id,
        details={"revision": revision.number, "approval_event_id": str(event.id)},
    )
    await session.commit()
    return event


async def _pending_submission(
    session: AsyncSession, principal: Principal, proposal: Proposal
) -> ApprovalEvent:
    if proposal.status != ProposalStatus.APPROVAL_PENDING:
        raise ConflictError("The proposal is not awaiting approval", code="not_pending_approval")
    event = await repo.latest_event(session, principal.workspace_id, proposal.id)
    if event is None or event.decision != ApprovalDecision.SUBMITTED:
        raise ApprovalCheckError("No pending submission was found", code="submission_missing")
    return event


async def approve(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID, comment: str | None
) -> ApprovalEvent:
    # Phase 1: read-only checks, then end the transaction before the storage read.
    proposal = await load_proposal(session, principal, proposal_id)
    submitted = await _pending_submission(session, principal, proposal)
    if (
        get_settings().approval_requires_second_person
        and not principal.is_super_admin
        and submitted.actor_id == principal.user_id
    ):
        raise PermissionDeniedError(
            "A different person must approve this proposal", code="self_approval_forbidden"
        )
    revision = await require_current_revision(session, proposal)
    pdf = await require_pdf(session, revision)
    await session.commit()
    stored = await stored_sha256(pdf)

    # Phase 2: lock and re-verify everything; state may have moved during the storage read.
    proposal = await load_proposal(session, principal, proposal_id, lock=True)
    submitted = await _pending_submission(session, principal, proposal)
    if (
        get_settings().approval_requires_second_person
        and not principal.is_super_admin
        and submitted.actor_id == principal.user_id
    ):
        raise PermissionDeniedError(
            "A different person must approve this proposal", code="self_approval_forbidden"
        )
    revision = await require_current_revision(session, proposal)
    pdf = await require_pdf(session, revision)
    delivery = await repo.open_delivery(session, principal.workspace_id, proposal.id, lock=True)
    if delivery is None or delivery.status != EmailDeliveryStatus.APPROVAL_PENDING:
        raise ApprovalCheckError("The submitted email is no longer pending", code="email_changed")
    problem = binding_problem(
        submitted, revision=revision, pdf=pdf, stored_sha=stored, delivery=delivery
    )
    if problem:
        log.warning("approval_refused", proposal_id=str(proposal.id), code=problem)
        raise ApprovalCheckError("The submission no longer matches: re-submit it", code=problem)

    proposal_state.transition(proposal, ProposalStatus.APPROVED)
    email_state.transition(delivery, EmailDeliveryStatus.APPROVED)
    event = _event(
        proposal,
        revision,
        ApprovalDecision.APPROVED,
        principal,
        artifact_sha256=pdf.sha256,
        delivery=delivery,
        comment=comment,
    )
    session.add(event)
    audit.record(
        session,
        principal=principal,
        action="proposal.approved",
        entity_type="proposal",
        entity_id=proposal.id,
        prospect_id=proposal.prospect_id,
        details={"revision": revision.number, "approval_event_id": str(event.id)},
    )
    await session.commit()
    return event


async def reject(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID, comment: str | None
) -> ApprovalEvent:
    proposal = await load_proposal(session, principal, proposal_id, lock=True)
    submitted = await _pending_submission(session, principal, proposal)
    revision = await require_current_revision(session, proposal)
    delivery = await repo.open_delivery(session, principal.workspace_id, proposal.id, lock=True)
    proposal_state.transition(proposal, ProposalStatus.REJECTED)
    if delivery is not None:
        email_state.transition(delivery, EmailDeliveryStatus.CANCELLED)
    event = _event(
        proposal,
        revision,
        ApprovalDecision.REJECTED,
        principal,
        artifact_sha256=submitted.artifact_sha256,
        delivery=delivery,
        comment=comment,
    )
    session.add(event)
    audit.record(
        session,
        principal=principal,
        action="proposal.rejected",
        entity_type="proposal",
        entity_id=proposal.id,
        prospect_id=proposal.prospect_id,
        details={"revision": revision.number, "approval_event_id": str(event.id)},
    )
    await session.commit()
    return event
