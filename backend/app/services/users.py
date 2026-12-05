import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.permissions import Role
from app.core.principal import Principal
from app.core.security import hash_password_async
from app.models.identity import User, WorkspaceMembership
from app.repositories import identity as repo
from app.services import audit


async def add_member(
    session: AsyncSession,
    principal: Principal,
    *,
    email: str,
    full_name: str,
    role: Role,
    password: str,
) -> tuple[User, WorkspaceMembership]:
    """Creates the user, or adds an existing user without changing their password."""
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
        workspace_id=principal.workspace_id, user_id=user.id, role=role
    )
    session.add(membership)
    audit.record(
        session,
        principal=principal,
        action="member.added",
        entity_type="user",
        entity_id=user.id,
        details={"role": role.value},
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("This user is already a member of the workspace") from exc
    return user, membership


async def change_role(
    session: AsyncSession, principal: Principal, user_id: uuid.UUID, role: Role
) -> WorkspaceMembership:
    membership = await repo.get_membership(session, principal.workspace_id, user_id)
    if membership is None:
        raise NotFoundError("Member not found")
    if user_id == principal.user_id and role != Role.SUPER_ADMIN:
        raise AppError("You cannot remove your own super admin role", code="self_lockout")
    previous = membership.role
    membership.role = role
    audit.record(
        session,
        principal=principal,
        action="member.role_changed",
        entity_type="user",
        entity_id=user_id,
        details={"from": previous.value, "to": role.value},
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
