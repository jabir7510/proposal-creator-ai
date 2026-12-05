import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.permissions import SUPER_ADMIN_ROLE, Permission
from app.core.principal import Principal
from app.models.identity import WorkspaceRole
from app.repositories import identity as repo
from app.services import audit

_RESERVED_NAMES = {SUPER_ADMIN_ROLE, "super admin", "superadmin"}


def _validate_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise AppError("Role name is required", code="invalid_role_name")
    if cleaned.lower() in _RESERVED_NAMES:
        raise AppError(
            "That role name is reserved for the built-in Super Admin", code="reserved_role_name"
        )
    return cleaned


def _dedupe_permissions(permissions: list[Permission]) -> list[str]:
    return sorted({p.value for p in permissions})


async def create_role(
    session: AsyncSession,
    principal: Principal,
    *,
    name: str,
    description: str,
    permissions: list[Permission],
) -> WorkspaceRole:
    cleaned = _validate_name(name)
    perms = _dedupe_permissions(permissions)
    role = WorkspaceRole(
        id=uuid.uuid4(),
        workspace_id=principal.workspace_id,
        name=cleaned,
        description=description.strip(),
        permissions=perms,
    )
    session.add(role)
    audit.record(
        session,
        principal=principal,
        action="role.created",
        entity_type="workspace_role",
        entity_id=role.id,
        details={"name": cleaned, "permissions": perms},
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("A role with this name already exists") from exc
    await session.refresh(role)
    return role


async def update_role(
    session: AsyncSession,
    principal: Principal,
    role_id: uuid.UUID,
    *,
    name: str | None = None,
    description: str | None = None,
    permissions: list[Permission] | None = None,
) -> WorkspaceRole:
    role = await repo.get_role(session, principal.workspace_id, role_id)
    if role is None:
        raise NotFoundError("Role not found")
    if name is not None:
        role.name = _validate_name(name)
    if description is not None:
        role.description = description.strip()
    if permissions is not None:
        role.permissions = _dedupe_permissions(permissions)
    audit.record(
        session,
        principal=principal,
        action="role.updated",
        entity_type="workspace_role",
        entity_id=role.id,
        details={"name": role.name, "permissions": role.permissions},
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("A role with this name already exists") from exc
    await session.refresh(role)
    return role


async def delete_role(session: AsyncSession, principal: Principal, role_id: uuid.UUID) -> None:
    role = await repo.get_role(session, principal.workspace_id, role_id)
    if role is None:
        raise NotFoundError("Role not found")
    if await repo.count_members_with_role(session, principal.workspace_id, role_id) > 0:
        raise ConflictError("Reassign users from this role before deleting it", code="role_in_use")
    await session.delete(role)
    audit.record(
        session,
        principal=principal,
        action="role.deleted",
        entity_type="workspace_role",
        entity_id=role.id,
        details={"name": role.name},
    )
    await session.commit()
