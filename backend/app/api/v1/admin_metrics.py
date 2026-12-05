"""Admin-only Prometheus text metrics. Labels are bounded enums and model names: no IDs or PII."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select

from app.api.deps import SessionDep, require
from app.core.permissions import Permission
from app.core.principal import Principal
from app.models.analysis import AIUsageRecord
from app.models.jobs import Job, JobStatus, OutboxEvent
from app.models.proposals import EmailDelivery
from app.observability.metrics import CONTENT_TYPE, escape, http_metrics

router = APIRouter(tags=["admin"])
MetricsReader = Annotated[Principal, Depends(require(Permission.METRICS_READ))]


def _family(lines: list[str], name: str, help_: str, kind: str, samples: list[str]) -> None:
    lines += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}", *samples]


@router.get("/admin/metrics", response_class=Response)
async def metrics(_: MetricsReader, session: SessionDep) -> Response:
    jobs = (
        await session.execute(
            select(Job.job_type, Job.status, func.count()).group_by(Job.job_type, Job.status)
        )
    ).all()
    oldest = (
        await session.execute(
            select(Job.job_type, func.extract("epoch", func.now() - func.min(Job.created_at)))
            .where(Job.status == JobStatus.QUEUED)
            .group_by(Job.job_type)
        )
    ).all()
    outbox_pending = await session.scalar(
        select(func.count()).select_from(OutboxEvent).where(OutboxEvent.published_at.is_(None))
    )
    emails = (
        await session.execute(
            select(EmailDelivery.status, func.count()).group_by(EmailDelivery.status)
        )
    ).all()
    tokens = (
        await session.execute(
            select(
                AIUsageRecord.model,
                func.coalesce(func.sum(AIUsageRecord.input_tokens), 0),
                func.coalesce(func.sum(AIUsageRecord.output_tokens), 0),
            ).group_by(AIUsageRecord.model)
        )
    ).all()

    lines = http_metrics.render()
    _family(
        lines,
        "jobs_total",
        "Jobs by type and status.",
        "gauge",
        [f'jobs_total{{job_type="{escape(t)}",status="{s.value}"}} {n}' for t, s, n in jobs],
    )
    _family(
        lines,
        "jobs_oldest_queued_age_seconds",
        "Age of the oldest queued job per type.",
        "gauge",
        [
            f'jobs_oldest_queued_age_seconds{{job_type="{escape(t)}"}} {max(float(a), 0):.0f}'
            for t, a in oldest
        ],
    )
    _family(
        lines,
        "outbox_pending_events",
        "Outbox events not yet published.",
        "gauge",
        [f"outbox_pending_events {outbox_pending or 0}"],
    )
    _family(
        lines,
        "email_deliveries_total",
        "Email deliveries by status.",
        "gauge",
        [f'email_deliveries_total{{status="{s.value}"}} {n}' for s, n in emails],
    )
    _family(
        lines,
        "ai_tokens_total",
        "AI tokens used by model and direction.",
        "counter",
        [
            f'ai_tokens_total{{model="{escape(m)}",direction="{d}"}} {v}'
            for m, i, o in tokens
            for d, v in (("input", i), ("output", o))
        ],
    )
    return Response("\n".join(lines) + "\n", media_type=CONTENT_TYPE)
