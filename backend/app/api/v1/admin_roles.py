import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import Field

from app.api.deps import SessionDep, require
from app.core.permissions import Permission, parse_permissions
from app.core.principal import Principal
from app.models.identity import WorkspaceRole
from app.repositories import identity as repo
from app.schemas.common import InputSchema, Schema
from app.services import roles as service

router = APIRouter(prefix="/admin/roles", tags=["admin"])
Admin = Annotated[Principal, Depends(require(Permission.USER_MANAGE))]


class RoleDefinitionOut(Schema):
    id: uuid.UUID
    name: str
    description: str
    permissions: list[Permission]
    member_count: int
    created_at: datetime
    updated_at: datetime


class RoleCreate(InputSchema):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    permissions: list[Permission] = Field(default_factory=list)


class RoleUpdate(InputSchema):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
    permissions: list[Permission] | None = None


def _to_out(role: WorkspaceRole, member_count: int) -> RoleDefinitionOut:
    return RoleDefinitionOut(
        id=role.id,
        name=role.name,
        description=role.description,
        permissions=sorted(parse_permissions(role.permissions)),
        member_count=member_count,
        created_at=role.created_at,
        updated_at=role.updated_at,
    )


@router.get("", response_model=list[RoleDefinitionOut])
async def list_roles(principal: Admin, session: SessionDep) -> list[RoleDefinitionOut]:
    rows = await repo.list_roles(session, principal.workspace_id)
    return [_to_out(role, count) for role, count in rows]


@router.post("", response_model=RoleDefinitionOut, status_code=201)
async def create_role(body: RoleCreate, principal: Admin, session: SessionDep) -> RoleDefinitionOut:
    role = await service.create_role(
        session,
        principal,
        name=body.name,
        description=body.description,
        permissions=body.permissions,
    )
    return _to_out(role, 0)


@router.patch("/{role_id}", response_model=RoleDefinitionOut)
async def update_role(
    role_id: uuid.UUID, body: RoleUpdate, principal: Admin, session: SessionDep
) -> RoleDefinitionOut:
    role = await service.update_role(
        session,
        principal,
        role_id,
        name=body.name,
        description=body.description,
        permissions=body.permissions,
    )
    count = await repo.count_members_with_role(session, principal.workspace_id, role.id)
    return _to_out(role, count)


@router.delete("/{role_id}", status_code=204)
async def delete_role(role_id: uuid.UUID, principal: Admin, session: SessionDep) -> None:
    await service.delete_role(session, principal, role_id)
