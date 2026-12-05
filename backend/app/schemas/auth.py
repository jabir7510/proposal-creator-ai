import uuid

from pydantic import EmailStr, Field

from app.core.permissions import Permission
from app.schemas.common import InputSchema, Schema


class LoginRequest(InputSchema):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)
    workspace_id: uuid.UUID | None = None


class UserOut(Schema):
    id: uuid.UUID
    email: str
    full_name: str


class WorkspaceOut(Schema):
    id: uuid.UUID
    name: str
    slug: str
    default_currency: str


class MeOut(Schema):
    user: UserOut
    workspace: WorkspaceOut
    role: str
    is_super_admin: bool
    permissions: list[Permission]


class TokenOut(Schema):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 (OAuth token type, not a secret)
    expires_in: int
    me: MeOut


class PasswordResetIn(InputSchema):
    email: EmailStr


class PasswordResetConfirmIn(InputSchema):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=12, max_length=256)


class AcceptedOut(Schema):
    message: str
