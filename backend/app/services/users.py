import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.permissions import SUPER_ADMIN_ROLE
from app.core.principal import Principal
from app.core.security import hash_password_async
from app.models.identity import User, WorkspaceMembership, WorkspaceRole
from app.repositories import identity as repo
from app.services import audit


async def _resolve_role(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    is_super_admin: bool,
    custom_role_id: uuid.UUID | None,
) -> WorkspaceRole | None:
    if is_super_admin:
        if custom_role_id is not None:
            raise AppError("Super Admin cannot also have a custom role", code="invalid_role")
        return None
    if custom_role_id is None:
        raise AppError("Select Super Admin or a custom role", code="invalid_role")
    role = await repo.get_role(session, workspace_id, custom_role_id)
    if role is None:
        raise NotFoundError("Role not found")
    return role


def role_label(membership: WorkspaceMembership, custom_role: WorkspaceRole | None) -> str:
    if membership.is_super_admin:
        return SUPER_ADMIN_ROLE
    return custom_role.name if custom_role else "unassigned"


async def add_member(
    session: AsyncSession,
    principal: Principal,
    *,
    email: str,
    full_name: str,
    is_super_admin: bool,
    custom_role_id: uuid.UUID | None,
    password: str,
) -> tuple[User, WorkspaceMembership, WorkspaceRole | None]:
    """Creates the user, or adds an existing user without changing their password."""
    custom_role = await _resolve_role(
        session,
        principal.workspace_id,
        is_super_admin=is_super_admin,
        custom_role_id=custom_role_id,
    )
    user = await repo.get_user_by_email(session, email)
    if user is None:
        user = User(
            email=email.lower(),
            full_name=full_name,
            password_hash=await hash_password_async(password),
        )
        session.add(user)
        await session.flush()
    membership = WorkspaceMembership(
        workspace_id=principal.workspace_id,
        user_id=user.id,
        is_super_admin=is_super_admin,
        custom_role_id=custom_role.id if custom_role else None,
    )
    session.add(membership)
    audit.record(
        session,
        principal=principal,
        action="member.added",
        entity_type="user",
        entity_id=user.id,
        details={"role": role_label(membership, custom_role)},
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("This user is already a member of the workspace") from exc
    return user, membership, custom_role


async def change_role(
    session: AsyncSession,
    principal: Principal,
    user_id: uuid.UUID,
    *,
    is_super_admin: bool,
    custom_role_id: uuid.UUID | None,
) -> WorkspaceMembership:
    membership = await repo.get_membership(session, principal.workspace_id, user_id)
    if membership is None:
        raise NotFoundError("Member not found")
    if user_id == principal.user_id and not is_super_admin:
        raise AppError("You cannot remove your own super admin role", code="self_lockout")
    custom_role = await _resolve_role(
        session,
        principal.workspace_id,
        is_super_admin=is_super_admin,
        custom_role_id=custom_role_id,
    )
    prev_role = (
        await repo.get_role(session, principal.workspace_id, membership.custom_role_id)
        if membership.custom_role_id
        else None
    )
    previous = role_label(membership, prev_role)
    membership.is_super_admin = is_super_admin
    membership.custom_role_id = custom_role.id if custom_role else None
    audit.record(
        session,
        principal=principal,
        action="member.role_changed",
        entity_type="user",
        entity_id=user_id,
        details={"from": previous, "to": role_label(membership, custom_role)},
    )
    await session.commit()
    return membership


async def remove_member(session: AsyncSession, principal: Principal, user_id: uuid.UUID) -> None:
    if user_id == principal.user_id:
        raise AppError("You cannot remove yourself", code="self_lockout")
    membership = await repo.get_membership(session, principal.workspace_id, user_id)
    if membership is None:
        raise NotFoundError("Member not found")
    await session.delete(membership)
    audit.record(
        session, principal=principal, action="member.removed", entity_type="user", entity_id=user_id
    )
    await session.commit()
