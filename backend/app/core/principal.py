import uuid
from dataclasses import dataclass

from app.core.errors import PermissionDeniedError
from app.core.permissions import ROLE_PERMISSIONS, Permission, Role


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. `workspace_id` comes only from a verified token + membership."""

    user_id: uuid.UUID
    workspace_id: uuid.UUID
    role: Role
    email: str
    full_name: str

    @property
    def is_super_admin(self) -> bool:
        return self.role == Role.SUPER_ADMIN

    def can(self, permission: Permission) -> bool:
        return permission in ROLE_PERMISSIONS[self.role]

    def require(self, permission: Permission) -> None:
        if not self.can(permission):
            raise PermissionDeniedError("You do not have permission for this action")
