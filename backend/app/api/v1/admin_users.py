import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import EmailStr, Field

from app.api.deps import SessionDep, require
from app.core.permissions import Permission, Role
from app.core.principal import Principal
from app.core.security import MIN_PASSWORD_LENGTH
from app.repositories import identity as repo
from app.schemas.common import InputSchema, Schema
from app.services import users as service

router = APIRouter(prefix="/admin/users", tags=["admin"])
Admin = Annotated[Principal, Depends(require(Permission.USER_MANAGE))]


class MemberOut(Schema):
    user_id: uuid.UUID
    email: str
    full_name: str
    role: Role
    is_active: bool


class MemberCreate(InputSchema):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=200)
    role: Role
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=256)


class MemberUpdate(InputSchema):
    role: Role


@router.get("", response_model=list[MemberOut])
async def list_members(principal: Admin, session: SessionDep) -> list[MemberOut]:
    rows = await repo.list_members(session, principal.workspace_id)
    return [
        MemberOut(
            user_id=u.id, email=u.email, full_name=u.full_name, role=m.role, is_active=u.is_active
        )
        for u, m in rows
    ]


@router.post("", response_model=MemberOut, status_code=201)
async def add_member(body: MemberCreate, principal: Admin, session: SessionDep) -> MemberOut:
    user, membership = await service.add_member(
        session,
        principal,
        email=str(body.email),
        full_name=body.full_name,
        role=body.role,
        password=body.password,
    )
    return MemberOut(
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=membership.role,
        is_active=user.is_active,
    )


@router.patch("/{user_id}", status_code=204)
async def change_role(
    user_id: uuid.UUID, body: MemberUpdate, principal: Admin, session: SessionDep
) -> None:
    await service.change_role(session, principal, user_id, body.role)


@router.delete("/{user_id}", status_code=204)
async def remove_member(user_id: uuid.UUID, principal: Admin, session: SessionDep) -> None:
    await service.remove_member(session, principal, user_id)
