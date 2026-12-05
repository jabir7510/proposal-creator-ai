import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.principal import Principal
from app.models.identity import User, Workspace, WorkspaceMembership


async def load_principal(
    session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID
) -> Principal | None:
    row = (
        await session.execute(
            select(User.email, User.full_name, WorkspaceMembership.role)
            .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
            .where(
                User.id == user_id,
                User.is_active.is_(True),
                WorkspaceMembership.workspace_id == workspace_id,
            )
        )
    ).one_or_none()
    if row is None:
        return None
    return Principal(user_id, workspace_id, row.role, row.email, row.full_name)


async def get_user_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(select(User).where(User.email == email.lower()))


async def list_memberships(
    session: AsyncSession, user_id: uuid.UUID
) -> list[tuple[WorkspaceMembership, Workspace]]:
    rows = await session.execute(
        select(WorkspaceMembership, Workspace)
        .join(Workspace, Workspace.id == WorkspaceMembership.workspace_id)
        .where(WorkspaceMembership.user_id == user_id)
        .order_by(Workspace.name)
    )
    return [(m, w) for m, w in rows]


async def get_membership(
    session: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID
) -> WorkspaceMembership | None:
    return await session.scalar(
        select(WorkspaceMembership).where(
            WorkspaceMembership.workspace_id == workspace_id,
            WorkspaceMembership.user_id == user_id,
        )
    )


async def list_members(
    session: AsyncSession, workspace_id: uuid.UUID
) -> list[tuple[User, WorkspaceMembership]]:
    rows = await session.execute(
        select(User, WorkspaceMembership)
        .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
        .where(WorkspaceMembership.workspace_id == workspace_id)
        .order_by(User.full_name)
    )
    return [(u, m) for u, m in rows]


async def get_workspace_by_slug(session: AsyncSession, slug: str) -> Workspace | None:
    return await session.scalar(select(Workspace).where(Workspace.slug == slug))
