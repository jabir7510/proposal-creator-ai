"""The single transition function for proposals, plus approval invalidation on new revisions."""

import uuid

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError
from app.models.proposals import (
    ApprovalDecision,
    ApprovalEvent,
    EmailDelivery,
    EmailDeliveryStatus,
    Proposal,
    ProposalRevision,
    ProposalStatus,
)

S = ProposalStatus
ALLOWED: dict[ProposalStatus, frozenset[ProposalStatus]] = {
    S.DRAFT: frozenset({S.APPROVAL_PENDING, S.ARCHIVED}),
    S.APPROVAL_PENDING: frozenset({S.APPROVED, S.REJECTED, S.DRAFT}),
    S.APPROVED: frozenset({S.SENT, S.DRAFT}),  # draft: edited after approval
    S.REJECTED: frozenset({S.DRAFT, S.ARCHIVED}),
    S.SENT: frozenset({S.DRAFT, S.ARCHIVED}),  # draft: a follow-up revision
    S.ARCHIVED: frozenset(),
}

# Deliveries that may still be cancelled (before sending starts).
_CANCELLABLE = (
    EmailDeliveryStatus.DRAFT,
    EmailDeliveryStatus.APPROVAL_PENDING,
    EmailDeliveryStatus.APPROVED,
    EmailDeliveryStatus.QUEUED,
)


def transition(proposal: Proposal, new_status: ProposalStatus) -> None:
    if new_status not in ALLOWED[proposal.status]:
        raise ConflictError(
            f"Proposal cannot move from {proposal.status.value} to {new_status.value}",
            code="invalid_proposal_transition",
        )
    proposal.status = new_status


async def on_new_revision(
    session: AsyncSession,
    proposal: Proposal,
    previous: ProposalRevision | None,
    actor_id: uuid.UUID | None,
) -> None:
    """Call in the same transaction that adds a new revision. Any pending or granted approval
    for the previous revision is invalidated and its unsent deliveries are cancelled."""
    if previous is not None and proposal.status in (S.APPROVAL_PENDING, S.APPROVED):
        session.add(
            ApprovalEvent(
                id=uuid.uuid4(),
                workspace_id=proposal.workspace_id,
                proposal_id=proposal.id,
                revision_id=previous.id,
                decision=ApprovalDecision.INVALIDATED,
                actor_id=actor_id,
                revision_hash=previous.content_hash,
                comment="Superseded by a new revision",
            )
        )
        await session.execute(
            update(EmailDelivery)
            .where(
                EmailDelivery.proposal_id == proposal.id,
                EmailDelivery.status.in_(_CANCELLABLE),
            )
            .values(status=EmailDeliveryStatus.CANCELLED)
        )
    if proposal.status != S.DRAFT:
        transition(proposal, S.DRAFT)
