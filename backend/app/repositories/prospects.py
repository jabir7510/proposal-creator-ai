"""Prospect queries. Every function requires the caller's workspace ID."""

import uuid

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.prospects import Prospect, ProspectContact, ProspectStatus
from app.repositories.pagination import apply_keyset


async def get_prospect(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    *,
    with_contacts: bool = False,
    for_update: bool = False,
) -> Prospect | None:
    stmt = select(Prospect).where(Prospect.workspace_id == workspace_id, Prospect.id == prospect_id)
    if with_contacts:
        stmt = stmt.options(selectinload(Prospect.contacts))
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def list_prospects(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    status: ProspectStatus | None,
    search: str | None,
    cursor: str | None,
    limit: int,
) -> list[Prospect]:
    stmt: Select[Prospect] = select(Prospect).where(Prospect.workspace_id == workspace_id)
    if status:
        stmt = stmt.where(Prospect.status == status)
    if search:
        stmt = stmt.where(Prospect.company_name.ilike(f"%{_escape_like(search)}%", escape="\\"))
    stmt = apply_keyset(stmt, Prospect, cursor, limit)
    return list((await session.scalars(stmt)).all())


async def count_by_status(session: AsyncSession, workspace_id: uuid.UUID) -> dict[str, int]:
    rows = await session.execute(
        select(Prospect.status, func.count())
        .where(Prospect.workspace_id == workspace_id)
        .group_by(Prospect.status)
    )
    return {status: count for status, count in rows}


async def get_contact(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID, contact_id: uuid.UUID
) -> ProspectContact | None:
    return await session.scalar(
        select(ProspectContact).where(
            ProspectContact.workspace_id == workspace_id,
            ProspectContact.prospect_id == prospect_id,
            ProspectContact.id == contact_id,
        )
    )
