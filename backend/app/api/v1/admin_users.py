import uuid
from typing import Annotated, Self

from fastapi import APIRouter, Depends
from pydantic import EmailStr, Field, model_validator

from app.api.deps import SessionDep, require
from app.core.permissions import Permission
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
    is_super_admin: bool
    custom_role_id: uuid.UUID | None
    role_name: str
    is_active: bool


class _RoleAssignment(InputSchema):
    is_super_admin: bool = False
    custom_role_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _check_assignment(self) -> Self:
        if self.is_super_admin and self.custom_role_id is not None:
            raise ValueError("Super Admin cannot also have a custom role")
        if not self.is_super_admin and self.custom_role_id is None:
            raise ValueError("Select Super Admin or a custom role")
        return self


class MemberCreate(_RoleAssignment):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=256)


class MemberUpdate(_RoleAssignment):
    pass


@router.get("", response_model=list[MemberOut])
async def list_members(principal: Admin, session: SessionDep) -> list[MemberOut]:
    rows = await repo.list_members(session, principal.workspace_id)
    return [
        MemberOut(
            user_id=u.id,
            email=u.email,
            full_name=u.full_name,
            is_super_admin=m.is_super_admin,
            custom_role_id=m.custom_role_id,
            role_name=service.role_label(m, r),
            is_active=u.is_active,
        )
        for u, m, r in rows
    ]


@router.post("", response_model=MemberOut, status_code=201)
async def add_member(body: MemberCreate, principal: Admin, session: SessionDep) -> MemberOut:
    user, membership, custom_role = await service.add_member(
        session,
        principal,
        email=str(body.email),
        full_name=body.full_name,
        is_super_admin=body.is_super_admin,
        custom_role_id=body.custom_role_id,
        password=body.password,
    )
    return MemberOut(
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_super_admin=membership.is_super_admin,
        custom_role_id=membership.custom_role_id,
        role_name=service.role_label(membership, custom_role),
        is_active=user.is_active,
    )


@router.patch("/{user_id}", status_code=204)
async def change_role(
    user_id: uuid.UUID, body: MemberUpdate, principal: Admin, session: SessionDep
) -> None:
    await service.change_role(
        session,
        principal,
        user_id,
        is_super_admin=body.is_super_admin,
        custom_role_id=body.custom_role_id,
    )


@router.delete("/{user_id}", status_code=204)
async def remove_member(user_id: uuid.UUID, principal: Admin, session: SessionDep) -> None:
    await service.remove_member(session, principal, user_id)
