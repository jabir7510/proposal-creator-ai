"""Idempotency-Key support for job creation, upload completion, generation and send."""

import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ConflictError
from app.core.principal import Principal
from app.models.jobs import IdempotencyRecord

MAX_KEY_LENGTH = 128


def request_hash(body: Any) -> str:
    if isinstance(body, BaseModel):
        body = body.model_dump(mode="json")
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def run_idempotent[T: BaseModel](
    session: AsyncSession,
    principal: Principal,
    *,
    scope: str,
    key: str | None,
    body: Any,
    response_model: type[T],
    action: Callable[[], Awaitable[T]],
    status_code: int = 202,
) -> T:
    """Runs `action` once per (user, scope, key) and commits.

    `action` must NOT commit: its changes and the stored response commit in one transaction, so
    a crash can never leave work done without its idempotency record. A concurrent duplicate
    waits on the unique index, then replays the winner's response.
    """
    if key is None:
        result = await action()
        await session.commit()
        return result
    if not key or len(key) > MAX_KEY_LENGTH or not key.isprintable():
        raise AppError("Invalid Idempotency-Key", code="invalid_idempotency_key")
    digest = request_hash(body)
    existing = await session.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.workspace_id == principal.workspace_id,
            IdempotencyRecord.user_id == principal.user_id,
            IdempotencyRecord.scope == scope,
            IdempotencyRecord.key == key,
        )
    )
    if existing is not None:
        if existing.request_hash != digest:
            raise ConflictError(
                "Idempotency-Key was already used with a different request",
                code="idempotency_key_reused",
            )
        return response_model.model_validate(existing.response_body)

    result = await action()
    await session.flush()
    inserted = await session.scalar(
        insert(IdempotencyRecord)
        .values(
            workspace_id=principal.workspace_id,
            user_id=principal.user_id,
            scope=scope,
            key=key,
            request_hash=digest,
            response_status=status_code,
            response_body=result.model_dump(mode="json"),
        )
        .on_conflict_do_nothing()
        .returning(IdempotencyRecord.id)
    )
    if inserted is None:  # a concurrent request with the same key committed first
        await session.rollback()
        winner = await session.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.workspace_id == principal.workspace_id,
                IdempotencyRecord.user_id == principal.user_id,
                IdempotencyRecord.scope == scope,
                IdempotencyRecord.key == key,
            )
        )
        if winner is None or winner.request_hash != digest:
            raise ConflictError("Idempotency-Key conflict", code="idempotency_key_reused")
        return response_model.model_validate(winner.response_body)
    await session.commit()
    return result
