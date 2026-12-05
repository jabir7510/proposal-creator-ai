"""Proposal queries. Every function requires the caller's workspace ID."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.models.jobs import Job, JobStatus
from app.models.proposals import Proposal, ProposalArtifact, ProposalRevision
from app.repositories.pagination import apply_keyset

RENDER_JOB_TYPE = "proposal_render"


async def get_proposal(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    proposal_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Proposal | None:
    stmt = select(Proposal).where(Proposal.workspace_id == workspace_id, Proposal.id == proposal_id)
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def get_with_current_revision(
    session: AsyncSession, workspace_id: uuid.UUID, proposal_id: uuid.UUID
) -> tuple[Proposal, ProposalRevision] | None:
    """The proposal and its current revision in one query."""
    row = (
        await session.execute(
            select(Proposal, ProposalRevision)
            .join(
                ProposalRevision,
                (ProposalRevision.workspace_id == Proposal.workspace_id)
                & (ProposalRevision.proposal_id == Proposal.id)
                & (ProposalRevision.number == Proposal.current_revision_number),
            )
            .where(Proposal.workspace_id == workspace_id, Proposal.id == proposal_id)
        )
    ).one_or_none()
    return (row[0], row[1]) if row else None


async def get_revision(
    session: AsyncSession, workspace_id: uuid.UUID, proposal_id: uuid.UUID, number: int
) -> ProposalRevision | None:
    return await session.scalar(
        select(ProposalRevision).where(
            ProposalRevision.workspace_id == workspace_id,
            ProposalRevision.proposal_id == proposal_id,
            ProposalRevision.number == number,
        )
    )


async def get_revision_by_id(
    session: AsyncSession, workspace_id: uuid.UUID, revision_id: uuid.UUID
) -> tuple[ProposalRevision, Proposal] | None:
    row = (
        await session.execute(
            select(ProposalRevision, Proposal)
            .join(
                Proposal,
                (Proposal.workspace_id == ProposalRevision.workspace_id)
                & (Proposal.id == ProposalRevision.proposal_id),
            )
            .where(
                ProposalRevision.workspace_id == workspace_id, ProposalRevision.id == revision_id
            )
        )
    ).one_or_none()
    return (row[0], row[1]) if row else None


async def list_proposals(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    *,
    cursor: str | None,
    limit: int,
) -> list[Proposal]:
    stmt = select(Proposal).where(
        Proposal.workspace_id == workspace_id, Proposal.prospect_id == prospect_id
    )
    return list((await session.scalars(apply_keyset(stmt, Proposal, cursor, limit))).all())


async def list_revisions(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    proposal_id: uuid.UUID,
    *,
    cursor: str | None,
    limit: int,
) -> list[ProposalRevision]:
    """Revision metadata without the content JSON."""
    stmt = (
        select(ProposalRevision)
        .options(defer(ProposalRevision.content, raiseload=True))
        .where(
            ProposalRevision.workspace_id == workspace_id,
            ProposalRevision.proposal_id == proposal_id,
        )
    )
    return list((await session.scalars(apply_keyset(stmt, ProposalRevision, cursor, limit))).all())


async def list_artifacts(
    session: AsyncSession, workspace_id: uuid.UUID, revision_id: uuid.UUID
) -> list[ProposalArtifact]:
    return list(
        (
            await session.scalars(
                select(ProposalArtifact)
                .where(
                    ProposalArtifact.workspace_id == workspace_id,
                    ProposalArtifact.revision_id == revision_id,
                )
                .order_by(ProposalArtifact.kind, ProposalArtifact.page)
            )
        ).all()
    )


async def insert_artifacts(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    """Bulk insert; rows that already exist for (revision, kind, page) are left untouched.
    Returns how many rows were inserted."""
    if not rows:
        return 0
    result = await session.scalars(
        insert(ProposalArtifact)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["revision_id", "kind", "page"])
        .returning(ProposalArtifact.id)
    )
    return len(result.all())


async def latest_render_result(
    session: AsyncSession, workspace_id: uuid.UUID, revision_id: uuid.UUID
) -> dict[str, Any] | None:
    """Summary (slide count, reviewer warnings) of the latest succeeded render of a revision."""
    result = await session.scalar(
        select(Job.result)
        .where(
            Job.workspace_id == workspace_id,
            Job.entity_id == revision_id,
            Job.job_type == RENDER_JOB_TYPE,
            Job.status == JobStatus.SUCCEEDED,
        )
        .order_by(Job.created_at.desc())
        .limit(1)
    )
    return dict(result) if result else None
