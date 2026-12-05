"""Roles and permissions. Two built-in roles: Super Admin and Staff."""

from enum import StrEnum


class Role(StrEnum):
    SUPER_ADMIN = "super_admin"
    STAFF = "staff"


class Permission(StrEnum):
    PROSPECT_READ = "prospect:read"
    PROSPECT_WRITE = "prospect:write"
    DOCUMENT_WRITE = "document:write"
    ANALYSIS_RUN = "analysis:run"
    ESTIMATE_EDIT = "estimate:edit"
    PROPOSAL_READ = "proposal:read"
    PROPOSAL_EDIT = "proposal:edit"
    PROPOSAL_SUBMIT = "proposal:submit"
    PROPOSAL_APPROVE = "proposal:approve"
    PROPOSAL_SEND = "proposal:send"
    CATALOG_READ = "catalog:read"
    CATALOG_MANAGE = "catalog:manage"
    RATE_CARD_MANAGE = "rate_card:manage"
    USER_MANAGE = "user:manage"
    AUDIT_READ = "audit:read"
    METRICS_READ = "metrics:read"


_STAFF_RESTRICTED = {Permission.PROPOSAL_APPROVE, Permission.PROPOSAL_SEND}

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.SUPER_ADMIN: frozenset(Permission),
    Role.STAFF: frozenset(Permission) - _STAFF_RESTRICTED,
}


def has_permission(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]
