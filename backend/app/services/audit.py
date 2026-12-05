import uuid
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.principal import Principal
from app.models.audit import AuditEvent


def record(
    session: AsyncSession,
    *,
    action: str,
    entity_type: str,
    entity_id: uuid.UUID | str | None = None,
    principal: Principal | None = None,
    workspace_id: uuid.UUID | None = None,
    prospect_id: uuid.UUID | None = None,
    actor_type: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Adds an audit row to the caller's transaction, so it commits or rolls back with the change.

    `details` must hold safe metadata only (IDs, field names), never document text or secrets.
    """
    context = structlog.contextvars.get_contextvars()
    session.add(
        AuditEvent(
            workspace_id=principal.workspace_id if principal else workspace_id,
            actor_user_id=principal.user_id if principal else None,
            actor_type=actor_type or ("user" if principal else "system"),
            prospect_id=prospect_id,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id else None,
            correlation_id=context.get("correlation_id"),
            details=details or {},
        )
    )
