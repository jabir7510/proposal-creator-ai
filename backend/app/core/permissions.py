"""Permissions and built-in super admin constant.

Authorization is either the built-in `super_admin` (all permissions, all operations) or a
workspace-scoped custom role created from the dashboard with an explicit list of `Permission`s.
"""

from enum import StrEnum

SUPER_ADMIN_ROLE = "super_admin"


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


ALL_PERMISSIONS: frozenset[Permission] = frozenset(Permission)


def parse_permissions(values: list[str] | tuple[str, ...] | set[str]) -> frozenset[Permission]:
    """Converts stored permission strings into valid Permission enums, ignoring unknown entries."""
    valid = {p.value: p for p in Permission}
    return frozenset(valid[v] for v in values if v in valid)
