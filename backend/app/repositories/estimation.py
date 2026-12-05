"""Estimation queries. Every function requires the caller's workspace ID."""

import uuid

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from app.models.estimation import (
    Estimate,
    EstimateState,
    EstimationRole,
    PhaseTemplate,
    RateCard,
    RateCardStatus,
)
from app.repositories.pagination import apply_keyset

MAX_CATALOGUE_ROWS = 200


async def list_roles(session: AsyncSession, workspace_id: uuid.UUID) -> list[EstimationRole]:
    stmt = (
        select(EstimationRole)
        .where(EstimationRole.workspace_id == workspace_id, EstimationRole.is_active.is_(True))
        .order_by(EstimationRole.sort_order, EstimationRole.role_key)
        .limit(MAX_CATALOGUE_ROWS)
    )
    return list((await session.scalars(stmt)).all())


async def list_phases(session: AsyncSession, workspace_id: uuid.UUID) -> list[PhaseTemplate]:
    stmt = (
        select(PhaseTemplate)
        .where(PhaseTemplate.workspace_id == workspace_id)
        .order_by(PhaseTemplate.sort_order, PhaseTemplate.phase_key)
        .limit(MAX_CATALOGUE_ROWS)
    )
    return list((await session.scalars(stmt)).all())


# --------------------------------------------------------------------------- rate cards


async def get_rate_card(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    rate_card_id: uuid.UUID,
    *,
    with_lines: bool = False,
    for_update: bool = False,
) -> RateCard | None:
    stmt = select(RateCard).where(
        RateCard.workspace_id == workspace_id, RateCard.id == rate_card_id
    )
    if with_lines:
        stmt = stmt.options(selectinload(RateCard.lines))
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def get_approved_rate_card(
    session: AsyncSession, workspace_id: uuid.UUID, *, with_lines: bool = True
) -> RateCard | None:
    stmt = select(RateCard).where(
        RateCard.workspace_id == workspace_id, RateCard.status == RateCardStatus.APPROVED
    )
    if with_lines:
        stmt = stmt.options(selectinload(RateCard.lines))
    return await session.scalar(stmt)


async def approved_rate_card_id(session: AsyncSession, workspace_id: uuid.UUID) -> uuid.UUID | None:
    return await session.scalar(
        select(RateCard.id).where(
            RateCard.workspace_id == workspace_id, RateCard.status == RateCardStatus.APPROVED
        )
    )


async def list_rate_cards(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    status: RateCardStatus | None,
    cursor: str | None,
    limit: int,
) -> list[RateCard]:
    stmt: Select[RateCard] = select(RateCard).where(RateCard.workspace_id == workspace_id)
    if status:
        stmt = stmt.where(RateCard.status == status)
    stmt = apply_keyset(stmt, RateCard, cursor, limit)
    return list((await session.scalars(stmt)).all())


async def next_rate_card_version(session: AsyncSession, workspace_id: uuid.UUID, name: str) -> int:
    current = await session.scalar(
        select(func.max(RateCard.version_number)).where(
            RateCard.workspace_id == workspace_id, RateCard.name == name
        )
    )
    return (current or 0) + 1


async def known_role_keys(session: AsyncSession, workspace_id: uuid.UUID) -> set[str]:
    rows = await session.scalars(
        select(EstimationRole.role_key).where(EstimationRole.workspace_id == workspace_id)
    )
    return set(rows)


# --------------------------------------------------------------------------- estimates


def _with_children(stmt: Select[Estimate]) -> Select[Estimate]:
    return stmt.options(
        selectinload(Estimate.tasks),
        selectinload(Estimate.third_party_costs),
        selectinload(Estimate.discounts),
    )


async def get_estimate(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Estimate | None:
    stmt = _with_children(
        select(Estimate).where(
            Estimate.workspace_id == workspace_id,
            Estimate.prospect_id == prospect_id,
            Estimate.id == estimate_id,
        )
    )
    if for_update:
        stmt = stmt.with_for_update(of=Estimate)
    return await session.scalar(stmt)


async def get_current_estimate(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    *,
    with_children: bool = True,
    for_update: bool = False,
) -> Estimate | None:
    stmt = select(Estimate).where(
        Estimate.workspace_id == workspace_id,
        Estimate.prospect_id == prospect_id,
        Estimate.state == EstimateState.CURRENT,
    )
    if with_children:
        stmt = _with_children(stmt)
    if for_update:
        stmt = stmt.with_for_update(of=Estimate)
    return await session.scalar(stmt)


async def current_result(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> dict[str, object] | None:
    return await session.scalar(
        select(Estimate.result).where(
            Estimate.workspace_id == workspace_id,
            Estimate.prospect_id == prospect_id,
            Estimate.state == EstimateState.CURRENT,
        )
    )


async def find_by_job(
    session: AsyncSession, workspace_id: uuid.UUID, job_id: uuid.UUID
) -> Estimate | None:
    return await session.scalar(
        select(Estimate).where(
            Estimate.workspace_id == workspace_id, Estimate.source_job_id == job_id
        )
    )


async def next_estimate_version(session: AsyncSession, prospect_id: uuid.UUID) -> int:
    current = await session.scalar(
        select(func.max(Estimate.version_number)).where(Estimate.prospect_id == prospect_id)
    )
    return (current or 0) + 1


async def list_estimates(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    *,
    cursor: str | None,
    limit: int,
) -> list[Estimate]:
    stmt = select(Estimate).where(
        Estimate.workspace_id == workspace_id, Estimate.prospect_id == prospect_id
    )
    stmt = stmt.options(defer(Estimate.result, raiseload=True))  # lists never need the result
    return list((await session.scalars(apply_keyset(stmt, Estimate, cursor, limit))).all())
