import uuid
from dataclasses import dataclass

from app.core.errors import PermissionDeniedError
from app.core.permissions import ALL_PERMISSIONS, Permission


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. `workspace_id` comes only from a verified token + membership."""

    user_id: uuid.UUID
    workspace_id: uuid.UUID
    role: str
    email: str
    full_name: str
    is_super_admin: bool = False
    permissions: frozenset[Permission] = frozenset()
    custom_role_id: uuid.UUID | None = None

    def effective_permissions(self) -> frozenset[Permission]:
        return ALL_PERMISSIONS if self.is_super_admin else self.permissions

    def can(self, permission: Permission) -> bool:
        return self.is_super_admin or permission in self.permissions

    def require(self, permission: Permission) -> None:
        if not self.can(permission):
            raise PermissionDeniedError("You do not have permission for this action")
