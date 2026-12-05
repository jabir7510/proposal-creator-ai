"""API-side analysis operations: start a run, read results, review requirements, evidence."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError, PreconditionFailedError
from app.core.principal import Principal
from app.models.analysis import (
    AIUsageRecord,
    AnalysisRun,
    AnalysisRunStatus,
    CapabilityFit,
    Evidence,
    Requirement,
    RequirementEvidence,
    RequirementUserStatus,
)
from app.models.jobs import TERMINAL_JOB_STATUSES, Job
from app.models.prospects import ProspectStatus
from app.providers.ai import get_ai_provider
from app.repositories.pagination import apply_keyset
from app.schemas.analysis import RequirementUpdate
from app.schemas.jobs import JobAccepted
from app.services import audit, jobs
from app.services import prospects as prospect_service
from app.services.analysis_pipeline import transition_run

ANALYSIS_TASK = "analysis.run"
ACTIVE = (AnalysisRunStatus.QUEUED, AnalysisRunStatus.RUNNING)


def _model_name() -> str:
    settings = get_settings()
    if get_ai_provider().name == "fake":
        return "fake-deterministic-v1"
    return f"{settings.gemini_analysis_model}/{settings.gemini_reasoning_model}"


async def prospect_tokens_used(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> int:
    """Input plus output tokens recorded for every analysis run of the lead (one query)."""
    total = await session.scalar(
        select(func.coalesce(func.sum(AIUsageRecord.input_tokens + AIUsageRecord.output_tokens), 0))
        .select_from(AIUsageRecord)
        .join(
            AnalysisRun,
            (AnalysisRun.workspace_id == AIUsageRecord.workspace_id)
            & (AnalysisRun.id == AIUsageRecord.analysis_run_id),
        )
        .where(AnalysisRun.workspace_id == workspace_id, AnalysisRun.prospect_id == prospect_id)
    )
    return int(total or 0)


async def start_run(
    session: AsyncSession, principal: Principal, prospect_id: uuid.UUID
) -> JobAccepted:
    """Adds the run, its job and outbox event to the transaction (the caller commits)."""
    prospect = await prospect_service.get_or_404(session, principal, prospect_id, for_update=True)
    if prospect.status == ProspectStatus.ARCHIVED:
        raise ConflictError("Archived leads cannot be analysed", code="prospect_archived")
    used = await prospect_tokens_used(session, principal.workspace_id, prospect_id)
    if used >= get_settings().prospect_ai_token_budget:
        raise ConflictError(
            "This lead has used its AI budget. Ask an administrator to raise it.",
            code="prospect_ai_budget_exhausted",
        )
    active = (
        await session.execute(
            select(AnalysisRun, Job.status)
            .outerjoin(
                Job, (Job.workspace_id == AnalysisRun.workspace_id) & (Job.id == AnalysisRun.job_id)
            )
            .where(
                AnalysisRun.workspace_id == principal.workspace_id,
                AnalysisRun.prospect_id == prospect_id,
                AnalysisRun.status.in_(ACTIVE),
            )
        )
    ).first()
    if active is not None:
        run, job_status = active
        if job_status is None or job_status in TERMINAL_JOB_STATUSES:
            # The job gave up (retries exhausted or cancelled): close the orphaned run.
            transition_run(run, AnalysisRunStatus.FAILED)
            run.safe_error_code = run.safe_error_code or "job_ended"
            await session.flush()
        else:
            raise ConflictError(
                "An analysis is already running for this lead", code="analysis_in_progress"
            )
    run_id = uuid.uuid4()
    job = jobs.create_job(
        session,
        workspace_id=principal.workspace_id,
        job_type="analysis.run",
        task_name=ANALYSIS_TASK,
        queue="analysis",
        prospect_id=prospect_id,
        entity_id=run_id,
        created_by=principal.user_id,
        payload={"analysis_run_id": str(run_id)},
        max_retries=2,
    )
    await session.flush()
    session.add(
        AnalysisRun(
            id=run_id,
            workspace_id=principal.workspace_id,
            prospect_id=prospect_id,
            job_id=job.id,
            status=AnalysisRunStatus.QUEUED,
            provider=get_ai_provider().name,
            model=_model_name(),
            prompt_versions={},
            token_budget=get_settings().analysis_max_input_tokens,
            created_by=principal.user_id,
        )
    )
    if prospect.status in (
        ProspectStatus.NEW,
        ProspectStatus.QUALIFIED,
        ProspectStatus.ANALYSIS_READY,
    ):
        prospect.status = ProspectStatus.IN_ANALYSIS
    audit.record(
        session,
        principal=principal,
        action="analysis_run.requested",
        entity_type="analysis_run",
        entity_id=run_id,
        prospect_id=prospect_id,
    )
    return JobAccepted(job_id=job.id, status=job.status)


async def latest_runs(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> tuple[AnalysisRun | None, AnalysisRun | None]:
    """(latest run of any status, latest succeeded run)."""
    base = (
        select(AnalysisRun)
        .where(AnalysisRun.workspace_id == workspace_id, AnalysisRun.prospect_id == prospect_id)
        .order_by(AnalysisRun.created_at.desc(), AnalysisRun.id.desc())
        .limit(1)
    )
    latest = await session.scalar(base)
    if latest is None or latest.status == AnalysisRunStatus.SUCCEEDED:
        return latest, latest
    succeeded = await session.scalar(base.where(AnalysisRun.status == AnalysisRunStatus.SUCCEEDED))
    return latest, succeeded


async def fits_for_run(
    session: AsyncSession, workspace_id: uuid.UUID, run_id: uuid.UUID
) -> list[tuple[CapabilityFit, str]]:
    rows = await session.execute(
        select(CapabilityFit, Requirement.code)
        .join(
            Requirement,
            (Requirement.workspace_id == CapabilityFit.workspace_id)
            & (Requirement.id == CapabilityFit.requirement_id),
        )
        .where(CapabilityFit.workspace_id == workspace_id, CapabilityFit.analysis_run_id == run_id)
        .order_by(Requirement.code)
    )
    return [(f, code) for f, code in rows.all()]


def requirements_stmt(
    workspace_id: uuid.UUID, run_id: uuid.UUID, cursor: str | None, limit: int
) -> Select[Requirement]:
    stmt = (
        select(Requirement)
        .where(Requirement.workspace_id == workspace_id, Requirement.analysis_run_id == run_id)
        .options(
            selectinload(Requirement.evidence_links).selectinload(RequirementEvidence.evidence)
        )
    )
    return apply_keyset(stmt, Requirement, cursor, limit)


async def get_requirement_or_404(
    session: AsyncSession, principal: Principal, requirement_id: uuid.UUID, for_update: bool = False
) -> Requirement:
    stmt = (
        select(Requirement)
        .where(Requirement.workspace_id == principal.workspace_id, Requirement.id == requirement_id)
        .options(
            selectinload(Requirement.evidence_links).selectinload(RequirementEvidence.evidence)
        )
    )
    if for_update:
        stmt = stmt.with_for_update(of=Requirement)
    requirement = await session.scalar(stmt)
    if requirement is None:
        raise NotFoundError("Requirement not found")
    return requirement


async def update_requirement(
    session: AsyncSession,
    principal: Principal,
    requirement_id: uuid.UUID,
    expected_version: int,
    data: RequirementUpdate,
) -> Requirement:
    requirement = await get_requirement_or_404(session, principal, requirement_id, for_update=True)
    if requirement.version != expected_version:
        raise PreconditionFailedError("This requirement was changed by someone else. Reload.")
    changes = data.model_dump(exclude_unset=True)
    changed = sorted(k for k, v in changes.items() if getattr(requirement, k) != v)
    if not changed:
        return requirement
    for key in changed:
        setattr(requirement, key, changes[key])
    content = set(changed) - {"user_status"}
    if content and "user_status" not in changes:
        requirement.user_status = RequirementUserStatus.EDITED
    requirement.edited_by = principal.user_id
    requirement.edited_at = datetime.now(UTC)
    audit.record(
        session,
        principal=principal,
        action="requirement.updated",
        entity_type="requirement",
        entity_id=requirement.id,
        prospect_id=requirement.prospect_id,
        details={"fields": changed},
    )
    await session.commit()
    return await get_requirement_or_404(session, principal, requirement_id)


async def get_evidence_or_404(
    session: AsyncSession, principal: Principal, evidence_id: uuid.UUID
) -> Evidence:
    evidence = await session.scalar(
        select(Evidence).where(
            Evidence.workspace_id == principal.workspace_id, Evidence.id == evidence_id
        )
    )
    if evidence is None:
        raise NotFoundError("Evidence not found")
    return evidence
