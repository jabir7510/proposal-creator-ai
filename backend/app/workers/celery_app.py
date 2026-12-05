"""Celery application. Task modules only delegate to services."""

import pkgutil
from typing import Any

from celery import Celery
from celery.signals import setup_logging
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
