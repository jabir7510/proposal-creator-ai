"""Celery application. Task modules only delegate to services."""

import asyncio
import pkgutil
import threading
from typing import Any

from celery import Celery
from celery.signals import setup_logging, worker_ready, worker_shutdown
from kombu import Queue

from app.core.config import get_settings
from app.observability.logging import configure_logging

QUEUES = ("crawl", "ingestion", "analysis", "documents", "email")

settings = get_settings()
celery_app = Celery(
    "proposal_ai",
    broker=settings.redis_url.get_secret_value(),
    backend=settings.celery_result_backend.get_secret_value(),
    # Task modules are discovered by name: app/workers/tasks_*.py (plus system).
    include=["app.workers.system"]
    + [
        f"app.workers.{m.name}"
        for m in pkgutil.iter_modules(__import__("app.workers", fromlist=["x"]).__path__)
        if m.name.startswith("tasks_")
    ],
)
celery_app.conf.update(
    task_queues=[Queue(name) for name in QUEUES],
    task_default_queue="ingestion",
    task_routes={f"{name}.*": {"queue": name} for name in QUEUES},
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    result_expires=3600,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_soft_time_limit=540,
    task_time_limit=600,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": 3600},
    timezone="UTC",
    worker_redirect_stdouts=False,  # stdout already carries JSON log lines
)


@setup_logging.connect
def _json_logging(**_: Any) -> None:
    """Workers log the same scrubbed JSON as the API (connecting here stops Celery from
    installing its own console format)."""
    configure_logging(settings.log_level)


_relay_stop = threading.Event()
_relay_thread: threading.Thread | None = None


@worker_ready.connect
def _start_outbox_relay(**_: Any) -> None:
    """Runs the event-driven LISTEN/NOTIFY outbox relay inside the worker process."""
    global _relay_thread
    if _relay_thread is not None and _relay_thread.is_alive():
        return
    _relay_stop.clear()

    def _runner() -> None:
        from app.db.session import get_sessionmaker
        from app.services.outbox import run_relay

        asyncio.run(run_relay(get_sessionmaker(), stop_event=_relay_stop))

    _relay_thread = threading.Thread(target=_runner, name="outbox-relay", daemon=True)
    _relay_thread.start()


@worker_shutdown.connect
def _stop_outbox_relay(**_: Any) -> None:
    _relay_stop.set()
    if _relay_thread is not None:
        _relay_thread.join(timeout=2.0)
