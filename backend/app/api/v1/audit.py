import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.api.deps import SessionDep, require
from app.core.permissions import Permission
from app.core.principal import Principal
from app.models.audit import AuditEvent
from app.schemas.common import Page, Schema, decode_int_cursor, encode_cursor

router = APIRouter(tags=["audit"])
Auditor = Annotated[Principal, Depends(require(Permission.AUDIT_READ))]


class AuditEventOut(Schema):
    id: int
    actor_user_id: uuid.UUID | None
    actor_type: str
    prospect_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: str | None
    correlation_id: str | None
    details: dict[str, Any]
    created_at: datetime


@router.get("/audit-events", response_model=Page[AuditEventOut])
async def list_events(
    principal: Auditor,
    session: SessionDep,
    prospect_id: uuid.UUID | None = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> Page[AuditEventOut]:
    stmt = select(AuditEvent).where(AuditEvent.workspace_id == principal.workspace_id)
    if prospect_id:
        stmt = stmt.where(AuditEvent.prospect_id == prospect_id)
    if cursor:
        stmt = stmt.where(AuditEvent.id < decode_int_cursor(cursor))
    rows = list((await session.scalars(stmt.order_by(AuditEvent.id.desc()).limit(limit + 1))).all())
    items = rows[:limit]
    next_cursor = encode_cursor(items[-1].created_at, items[-1].id) if len(rows) > limit else None
    return Page(items=[AuditEventOut.model_validate(e) for e in items], next_cursor=next_cursor)
