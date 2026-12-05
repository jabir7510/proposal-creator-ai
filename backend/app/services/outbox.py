"""Transactional outbox relay: listens for Postgres NOTIFY and publishes to Celery."""

import asyncio
import contextlib
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import asyncpg
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.models.jobs import OutboxEvent

log = structlog.get_logger("outbox")
Sender = Callable[[str, str, dict[str, Any], str | None], None]
BATCH = 50
OUTBOX_CHANNEL = "outbox_events"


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
        except Exception as exc:  # broker down: keep the row, retry next wake
            log.warning("outbox_publish_failed", event_id=event.id, error=type(exc).__name__)
            break
        event.published_at = datetime.now(UTC)
    await session.commit()
    return sum(1 for e in rows if e.published_at is not None)


def celery_sender(task_name: str, queue: str, payload: dict[str, Any], cid: str | None) -> None:
    from app.workers.celery_app import celery_app

    celery_app.send_task(task_name, kwargs=payload, queue=queue, headers={"correlation_id": cid})


async def _drain(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    while True:
        async with sessionmaker() as session:
            published = await publish_pending(session, celery_sender)
        if published < BATCH:
            return


async def run_relay(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    sweep_interval: float = 30.0,
    stop_event: threading.Event | None = None,
) -> None:
    """Event-driven Postgres LISTEN/NOTIFY relay with a slow safety sweep for broker recovery."""
    dsn = get_settings().database_url.get_secret_value().replace("+asyncpg", "")
    log.info("outbox_relay_started", mode="listen_notify")
    while not (stop_event and stop_event.is_set()):
        conn: asyncpg.Connection | None = None
        try:
            conn = await asyncpg.connect(dsn)
            wake = asyncio.Event()
            await conn.add_listener(OUTBOX_CHANNEL, lambda *_, w=wake: w.set())
            await _drain(sessionmaker)
            while not (stop_event and stop_event.is_set()):
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(wake.wait(), timeout=sweep_interval)
                wake.clear()
                await _drain(sessionmaker)
        except Exception as exc:
            log.error("outbox_relay_error", error=type(exc).__name__)
            await asyncio.sleep(2.0)
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    await conn.close()
