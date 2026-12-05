"""Transactional outbox relay: publishes committed events to Celery (at-least-once)."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.jobs import OutboxEvent

log = structlog.get_logger("outbox")
Sender = Callable[[str, str, dict[str, Any], str | None], None]
BATCH = 50


async def publish_pending(session: AsyncSession, send: Sender) -> int:
    """Claims a batch with SKIP LOCKED so several relays never double-publish the same row."""
    rows = list(
        (
            await session.scalars(
                select(OutboxEvent)
                .where(OutboxEvent.published_at.is_(None))
                .order_by(OutboxEvent.id)
                .limit(BATCH)
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    for event in rows:
        event.attempts += 1
        try:
            send(event.task_name, event.queue, event.payload, event.correlation_id)
        except Exception as exc:  # broker down: keep the row, retry next poll
            log.warning("outbox_publish_failed", event_id=event.id, error=type(exc).__name__)
            break
        event.published_at = datetime.now(UTC)
    await session.commit()
    return sum(1 for e in rows if e.published_at is not None)


def celery_sender(task_name: str, queue: str, payload: dict[str, Any], cid: str | None) -> None:
    from app.workers.celery_app import celery_app

    celery_app.send_task(task_name, kwargs=payload, queue=queue, headers={"correlation_id": cid})


async def run_relay(sessionmaker: async_sessionmaker[AsyncSession], interval: float = 0.5) -> None:
    log.info("outbox_relay_started")
    while True:
        try:
            async with sessionmaker() as session:
                published = await publish_pending(session, celery_sender)
        except Exception as exc:  # database restart etc.: log and keep polling
            log.error("outbox_relay_error", error=type(exc).__name__)
            published = 0
        if published < BATCH:
            await asyncio.sleep(interval)
