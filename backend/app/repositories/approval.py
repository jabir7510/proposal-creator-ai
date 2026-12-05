"""Queries for approval and email delivery. Every function takes the workspace scope."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity import User
from app.models.proposals import (
    ApprovalEvent,
    ArtifactKind,
    EmailDelivery,
    EmailDeliveryStatus,
    Proposal,
    ProposalArtifact,
    ProposalRevision,
)
from app.repositories.pagination import apply_keyset

OPEN_DELIVERY_STATUSES = (
    EmailDeliveryStatus.DRAFT,
    EmailDeliveryStatus.APPROVAL_PENDING,
    EmailDeliveryStatus.APPROVED,
)
HISTORY_LIMIT = 50


async def get_proposal(
    session: AsyncSession, workspace_id: uuid.UUID, proposal_id: uuid.UUID, *, lock: bool = False
) -> Proposal | None:
    stmt = select(Proposal).where(Proposal.workspace_id == workspace_id, Proposal.id == proposal_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(stmt)


async def current_revision(session: AsyncSession, proposal: Proposal) -> ProposalRevision | None:
    if proposal.current_revision_number < 1:
        return None
    return await session.scalar(
        select(ProposalRevision).where(
            ProposalRevision.workspace_id == proposal.workspace_id,
            ProposalRevision.proposal_id == proposal.id,
            ProposalRevision.number == proposal.current_revision_number,
        )
    )


async def revision_artifacts(
    session: AsyncSession, workspace_id: uuid.UUID, revision_id: uuid.UUID
) -> list[ProposalArtifact]:
    """PDF and preview pages of one revision (PPTX is not part of approval)."""
    rows = await session.scalars(
        select(ProposalArtifact)
        .where(
            ProposalArtifact.workspace_id == workspace_id,
            ProposalArtifact.revision_id == revision_id,
            ProposalArtifact.kind.in_((ArtifactKind.PDF, ArtifactKind.PREVIEW_PNG)),
        )
        .order_by(ProposalArtifact.kind, ProposalArtifact.page)
    )
    return list(rows.all())


async def pdf_artifact(
    session: AsyncSession, workspace_id: uuid.UUID, revision_id: uuid.UUID
) -> ProposalArtifact | None:
    return await session.scalar(
        select(ProposalArtifact).where(
            ProposalArtifact.workspace_id == workspace_id,
            ProposalArtifact.revision_id == revision_id,
            ProposalArtifact.kind == ArtifactKind.PDF,
        )
    )


async def latest_event(
    session: AsyncSession, workspace_id: uuid.UUID, proposal_id: uuid.UUID
) -> ApprovalEvent | None:
    return await session.scalar(
        select(ApprovalEvent)
        .where(ApprovalEvent.workspace_id == workspace_id, ApprovalEvent.proposal_id == proposal_id)
        .order_by(ApprovalEvent.created_at.desc(), ApprovalEvent.id.desc())
        .limit(1)
    )


async def history(
    session: AsyncSession, workspace_id: uuid.UUID, proposal_id: uuid.UUID
) -> list[tuple[ApprovalEvent, str | None]]:
    """Newest first, bounded, with the actor's display name in the same query."""
    rows = await session.execute(
        select(ApprovalEvent, User.full_name)
        .outerjoin(User, User.id == ApprovalEvent.actor_id)
        .where(ApprovalEvent.workspace_id == workspace_id, ApprovalEvent.proposal_id == proposal_id)
        .order_by(ApprovalEvent.created_at.desc(), ApprovalEvent.id.desc())
        .limit(HISTORY_LIMIT)
    )
    return [(event, name) for event, name in rows.tuples()]


async def open_delivery(
    session: AsyncSession, workspace_id: uuid.UUID, proposal_id: uuid.UUID, *, lock: bool = False
) -> EmailDelivery | None:
    stmt = select(EmailDelivery).where(
        EmailDelivery.workspace_id == workspace_id,
        EmailDelivery.proposal_id == proposal_id,
        EmailDelivery.status.in_(OPEN_DELIVERY_STATUSES),
    )
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(stmt)


async def latest_delivery(
    session: AsyncSession, workspace_id: uuid.UUID, proposal_id: uuid.UUID
) -> EmailDelivery | None:
    return await session.scalar(
        select(EmailDelivery)
        .where(EmailDelivery.workspace_id == workspace_id, EmailDelivery.proposal_id == proposal_id)
        .order_by(EmailDelivery.created_at.desc(), EmailDelivery.id.desc())
        .limit(1)
    )


async def get_delivery(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    proposal_id: uuid.UUID,
    delivery_id: uuid.UUID,
    *,
    lock: bool = False,
) -> EmailDelivery | None:
    stmt = select(EmailDelivery).where(
        EmailDelivery.workspace_id == workspace_id,
        EmailDelivery.proposal_id == proposal_id,
        EmailDelivery.id == delivery_id,
    )
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(stmt)


async def list_deliveries(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    proposal_id: uuid.UUID,
    cursor: str | None,
    limit: int,
) -> list[EmailDelivery]:
    stmt = select(EmailDelivery).where(
        EmailDelivery.workspace_id == workspace_id, EmailDelivery.proposal_id == proposal_id
    )
    return list((await session.scalars(apply_keyset(stmt, EmailDelivery, cursor, limit))).all())
