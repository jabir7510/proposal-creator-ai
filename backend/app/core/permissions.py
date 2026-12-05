"""Roles and permissions. The single source of truth for authorization rules."""

from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    SALES = "sales"
    APPROVER = "approver"
    REVIEWER = "reviewer"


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


_READ = {
    Permission.PROSPECT_READ,
    Permission.PROPOSAL_READ,
    Permission.CATALOG_READ,
}
_SALES = _READ | {
    Permission.PROSPECT_WRITE,
    Permission.DOCUMENT_WRITE,
    Permission.ANALYSIS_RUN,
    Permission.ESTIMATE_EDIT,
    Permission.PROPOSAL_EDIT,
    Permission.PROPOSAL_SUBMIT,
}

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ADMIN: frozenset(Permission),
    Role.SALES: frozenset(_SALES),
    Role.APPROVER: frozenset(
        _READ | {Permission.PROPOSAL_APPROVE, Permission.PROPOSAL_SEND, Permission.AUDIT_READ}
    ),
    Role.REVIEWER: frozenset(_READ),
}


def has_permission(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]
