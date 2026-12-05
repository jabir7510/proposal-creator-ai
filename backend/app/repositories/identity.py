import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import ALL_PERMISSIONS, SUPER_ADMIN_ROLE, parse_permissions
from app.core.principal import Principal
from app.models.identity import User, Workspace, WorkspaceMembership, WorkspaceRole


async def load_principal(
    session: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID
) -> Principal | None:
    row = (
        await session.execute(
            select(
                User.email,
                User.full_name,
                WorkspaceMembership.is_super_admin,
                WorkspaceMembership.custom_role_id,
                WorkspaceRole.name.label("role_name"),
                WorkspaceRole.permissions.label("role_permissions"),
            )
            .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
            .outerjoin(
                WorkspaceRole,
                (WorkspaceRole.workspace_id == WorkspaceMembership.workspace_id)
                & (WorkspaceRole.id == WorkspaceMembership.custom_role_id),
            )
            .where(
                User.id == user_id,
                User.is_active.is_(True),
                WorkspaceMembership.workspace_id == workspace_id,
            )
        )
    ).one_or_none()
    if row is None:
        return None
    if row.is_super_admin:
        return Principal(
            user_id=user_id,
            workspace_id=workspace_id,
            role=SUPER_ADMIN_ROLE,
            email=row.email,
            full_name=row.full_name,
            is_super_admin=True,
            permissions=ALL_PERMISSIONS,
            custom_role_id=None,
        )
    return Principal(
        user_id=user_id,
        workspace_id=workspace_id,
        role=row.role_name or "unassigned",
        email=row.email,
        full_name=row.full_name,
        is_super_admin=False,
        permissions=parse_permissions(row.role_permissions or []),
        custom_role_id=row.custom_role_id,
    )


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
) -> list[tuple[User, WorkspaceMembership, WorkspaceRole | None]]:
    rows = await session.execute(
        select(User, WorkspaceMembership, WorkspaceRole)
        .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
        .outerjoin(
            WorkspaceRole,
            (WorkspaceRole.workspace_id == WorkspaceMembership.workspace_id)
            & (WorkspaceRole.id == WorkspaceMembership.custom_role_id),
        )
        .where(WorkspaceMembership.workspace_id == workspace_id)
        .order_by(User.full_name)
    )
    return [(u, m, r) for u, m, r in rows]


async def list_roles(
    session: AsyncSession, workspace_id: uuid.UUID
) -> list[tuple[WorkspaceRole, int]]:
    rows = await session.execute(
        select(WorkspaceRole, func.count(WorkspaceMembership.id))
        .outerjoin(
            WorkspaceMembership,
            (WorkspaceMembership.workspace_id == WorkspaceRole.workspace_id)
            & (WorkspaceMembership.custom_role_id == WorkspaceRole.id),
        )
        .where(WorkspaceRole.workspace_id == workspace_id)
        .group_by(WorkspaceRole.id)
        .order_by(WorkspaceRole.name)
    )
    return [(r, count) for r, count in rows]


async def get_role(
    session: AsyncSession, workspace_id: uuid.UUID, role_id: uuid.UUID
) -> WorkspaceRole | None:
    return await session.scalar(
        select(WorkspaceRole).where(
            WorkspaceRole.workspace_id == workspace_id,
            WorkspaceRole.id == role_id,
        )
    )


async def count_members_with_role(
    session: AsyncSession, workspace_id: uuid.UUID, role_id: uuid.UUID
) -> int:
    count = await session.scalar(
        select(func.count(WorkspaceMembership.id)).where(
            WorkspaceMembership.workspace_id == workspace_id,
            WorkspaceMembership.custom_role_id == role_id,
        )
    )
    return int(count or 0)


async def get_workspace_by_slug(session: AsyncSession, slug: str) -> Workspace | None:
    return await session.scalar(select(Workspace).where(Workspace.slug == slug))
