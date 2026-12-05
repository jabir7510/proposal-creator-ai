"""WBS drafting (spec stage 5): AI from analysed requirements, phase template otherwise.

The model only proposes tasks, roles, effort ranges and dependencies. It never sets rates,
prices or dates: `WbsDraft` has no field for them, the estimator computes all of it, and the
draft is validated against the role catalogue and phase templates before it is stored.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.errors import AppError
from app.domain import estimation as domain
from app.domain.contracts import RequirementRef, WbsDraft, WbsTask
from app.models.estimation import EstimationRole, PhaseTemplate
from app.providers.ai import get_ai_provider, prompts
from app.providers.ai.base import (
    AIProviderError,
    SourceText,
    StructuredRequest,
    error_message,
)
from app.repositories import estimation as repo
from app.repositories import prospects as prospect_repo
from app.services import analysis_read, audit
from app.services.estimation import Catalogue, create_version

log = structlog.get_logger("wbs_drafting")
WBS_TASK = "estimation.wbs_draft"
MAX_REQUIREMENTS = 150
CAPPED_DESCRIPTION_CHARS = 160  # when the provider limits the size of one request
INSTRUCTIONS = prompts.ESTIMATION_WBS_DRAFT
PROMPT_VERSION = prompts.version("estimation_wbs_draft", INSTRUCTIONS)
CAPPED_INSTRUCTIONS = f"{INSTRUCTIONS} {prompts.CAPPED_WBS_DRAFT}"


class DraftError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message
        self.retryable = retryable


@dataclass(frozen=True)
class DraftInputs:
    roles: list[EstimationRole]
    phases: list[PhaseTemplate]
    analysis_run_id: uuid.UUID | None
    requirements: list[RequirementRef]


def template_draft(phases: list[PhaseTemplate]) -> WbsDraft:
    tasks = [WbsTask.model_validate(t) for p in phases for t in p.default_tasks]
    return WbsDraft(
        source="template",
        tasks=tuple(tasks),
        assumptions=(
            "No analysed requirements were available; the WBS uses the standard phase template "
            "and must be reviewed against the prospect's scope.",
        ),
    )


def ai_request(inputs: DraftInputs, *, capped: bool = False) -> StructuredRequest:
    instructions = CAPPED_INSTRUCTIONS if capped else INSTRUCTIONS
    chars = CAPPED_DESCRIPTION_CHARS if capped else None
    reqs = inputs.requirements[:MAX_REQUIREMENTS]
    return StructuredRequest(
        task=WBS_TASK,
        prompt_version=prompts.version("estimation_wbs_draft", instructions),
        instructions=instructions,
        # Requirement text derives from untrusted documents: passed as data, never instructions.
        sources=tuple(
            SourceText(ref=r.code, label=f"Requirement {r.code}", text=r.description[:chars])
            for r in reqs
        ),
        context={
            "roles": [
                {"role_key": r.role_key, "name": r.name, "default_seniority": r.default_seniority}
                for r in inputs.roles
            ],
            "phases": [{"phase_key": p.phase_key, "name": p.name} for p in inputs.phases],
            "requirements": [
                {
                    "code": r.code,
                    "category": r.category,
                    "priority": r.priority,
                    "confidence": r.confidence,
                    "is_inferred": r.is_inferred,
                }
                for r in reqs
            ],
        },
        reasoning=True,
    )


async def produce_draft(inputs: DraftInputs, mode: str) -> WbsDraft:
    if mode == "template" or not inputs.requirements:
        return template_draft(inputs.phases)
    try:
        provider = get_ai_provider()
        request = ai_request(inputs, capped=provider.max_input_tokens is not None)
        draft, usage = await provider.generate(request, WbsDraft)
    except AIProviderError as exc:
        if exc.retryable:
            message = "The AI provider could not draft the WBS"
        elif exc.code in ("ai_request_too_large", "ai_output_truncated"):
            message = (
                "The work breakdown is too large for the AI provider's token limit. "
                "Use the template draft, Gemini or a higher Groq tier."
            )
        else:
            message = error_message(exc.code)
        raise DraftError(exc.code, message, retryable=exc.retryable) from exc
    log.info("wbs_drafted", tasks=len(draft.tasks), model=usage.model)
    return draft.model_copy(update={"source": "ai"})


async def run_draft(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    job_id: uuid.UUID,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    user_id: uuid.UUID | None,
    mode: str,
    progress: Callable[[int, str], Awaitable[None]],
) -> dict[str, Any]:
    """Job body. Idempotent: a retried job returns the version it already created."""
    async with sessionmaker() as session:
        existing = await repo.find_by_job(session, workspace_id, job_id)
        if existing is not None:
            return _summary(existing.id, existing.version_number, existing.source, None)
        if await prospect_repo.get_prospect(session, workspace_id, prospect_id) is None:
            raise DraftError("prospect_not_found", "The lead no longer exists")
        run_id, requirements = await analysis_read.latest_requirements(
            session, workspace_id, prospect_id
        )
        inputs = DraftInputs(
            roles=await repo.list_roles(session, workspace_id),
            phases=await repo.list_phases(session, workspace_id),
            analysis_run_id=run_id,
            requirements=requirements,
        )
    if not inputs.roles or not inputs.phases:
        raise DraftError("catalogue_missing", "Roles and phase templates are not configured")

    # No transaction is open during the model call.
    await progress(30, "drafting")
    draft = await produce_draft(inputs, mode)
    try:
        domain.validate_wbs(
            draft.tasks,
            {r.role_key: domain.RoleInfo(r.role_key, r.name) for r in inputs.roles},
            {
                p.phase_key: domain.PhaseInfo(p.phase_key, p.name, p.sort_order)
                for p in inputs.phases
            },
            max_tasks=get_settings().estimation_max_tasks,
        )
    except domain.EstimationInputError as exc:
        log.warning("wbs_draft_invalid", code=exc.code)
        raise DraftError("wbs_invalid", "The drafted WBS failed validation") from exc

    await progress(70, "calculating")
    async with sessionmaker() as session:
        await prospect_repo.get_prospect(session, workspace_id, prospect_id, for_update=True)
        existing = await repo.find_by_job(session, workspace_id, job_id)
        if existing is not None:  # a concurrent duplicate delivery finished first
            return _summary(existing.id, existing.version_number, existing.source, None)
        previous = await repo.get_current_estimate(
            session, workspace_id, prospect_id, for_update=True
        )
        catalogue = await Catalogue.load(session, workspace_id)
        try:
            estimate = await create_version(
                session,
                workspace_id=workspace_id,
                prospect_id=prospect_id,
                previous=previous,
                draft=draft,
                catalogue=catalogue,
                created_by=user_id,
                analysis_run_id=inputs.analysis_run_id,
                source_job_id=job_id,
            )
        except AppError as exc:
            raise DraftError(exc.code, "The drafted WBS could not be estimated") from exc
        audit.record(
            session,
            workspace_id=workspace_id,
            actor_type="system",
            action="estimate.drafted",
            entity_type="estimate",
            entity_id=estimate.id,
            prospect_id=prospect_id,
            details={
                "job_id": str(job_id),
                "source": draft.source,
                "tasks": len(draft.tasks),
                "version_number": estimate.version_number,
            },
        )
        await session.commit()
        return _summary(estimate.id, estimate.version_number, draft.source, len(draft.tasks))


def _summary(
    estimate_id: uuid.UUID, version_number: int, source: str, tasks: int | None
) -> dict[str, Any]:
    return {
        "estimate_id": str(estimate_id),
        "version_number": version_number,
        "source": source,
        **({"tasks": tasks} if tasks is not None else {}),
    }
