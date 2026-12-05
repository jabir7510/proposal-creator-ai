"""Estimates: versioning, synchronous deterministic calculation, WBS edits and draft jobs.

Only the CURRENT version of a prospect's estimate is editable. Every edit validates the whole
WBS and recalculates the stored result in the same transaction, using the currently approved
rate card, so the stored result always matches the stored inputs. `recalculate` freezes the
current version (SUPERSEDED) and creates the next version.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, NotFoundError, PreconditionFailedError
from app.core.principal import Principal
from app.domain import estimation as domain
from app.domain.contracts import WbsDraft, WbsTask
from app.models.estimation import (
    DiscountKind,
    Estimate,
    EstimateDiscount,
    EstimateState,
    EstimateTask,
    EstimateThirdPartyCost,
    EstimationRole,
    PhaseTemplate,
    RateCard,
)
from app.models.jobs import Job
from app.repositories import estimation as repo
from app.repositories import prospects as prospect_repo
from app.schemas.estimation import (
    DiscountIn,
    DraftRequest,
    EstimateUpdate,
    TaskCreate,
    TaskUpdate,
    ThirdPartyCostIn,
)
from app.schemas.jobs import JobAccepted
from app.services import audit, jobs
from app.services.idempotency import run_idempotent

DRAFT_TASK = "estimation.draft_wbs"
DRAFT_QUEUE = "analysis"
MAX_THIRD_PARTY = 50
MAX_DISCOUNTS = 10
TASK_FIELDS = tuple(WbsTask.model_fields)


class EstimateInputError(AppError):
    status_code = 422


def next_monday(today: date) -> date:
    return today + timedelta(days=(7 - today.weekday()) % 7 or 7)


# --------------------------------------------------------------------------- conversion


def task_to_contract(task: EstimateTask) -> WbsTask:
    return WbsTask(
        code=task.code,
        name=task.name,
        description=task.description,
        deliverable=task.deliverable,
        acceptance_criteria=task.acceptance_criteria,
        phase=task.phase,
        category=task.category,
        role_key=task.role_key,
        seniority=task.seniority,
        effort_low_hours=task.effort_low_hours,
        effort_likely_hours=task.effort_likely_hours,
        effort_high_hours=task.effort_high_hours,
        depends_on=tuple(task.depends_on),
        requirement_codes=tuple(task.requirement_codes),
        uncertainty=task.uncertainty,
        rationale=task.rationale,
    )


def task_row(estimate: Estimate, task: WbsTask, position: int) -> EstimateTask:
    values = task.model_dump()
    values["depends_on"] = list(task.depends_on)
    values["requirement_codes"] = list(task.requirement_codes)
    return EstimateTask(
        id=uuid.uuid4(),
        workspace_id=estimate.workspace_id,
        estimate_id=estimate.id,
        position=position,
        **values,
    )


def role_infos(roles: list[EstimationRole]) -> dict[str, domain.RoleInfo]:
    return {
        r.role_key: domain.RoleInfo(r.role_key, r.name, r.sort_order, r.default_allocation)
        for r in roles
    }


def phase_infos(phases: list[PhaseTemplate]) -> dict[str, domain.PhaseInfo]:
    return {p.phase_key: domain.PhaseInfo(p.phase_key, p.name, p.sort_order) for p in phases}


def rate_card_input(card: RateCard | None) -> domain.RateCardInput | None:
    if card is None:
        return None
    return domain.RateCardInput(
        id=card.id,
        version_label=card.version_label,
        currency=card.currency,
        rates={(line.role_key, line.seniority): line.hourly_rate for line in card.lines},
    )


def _domain_error(exc: domain.EstimationInputError) -> EstimateInputError:
    return EstimateInputError(exc.message, code=exc.code)


# --------------------------------------------------------------------------- calculation


class Catalogue:
    """Roles, phases and the approved rate card, loaded once per operation (3 queries)."""

    def __init__(
        self,
        roles: list[EstimationRole],
        phases: list[PhaseTemplate],
        rate_card: RateCard | None,
        default_currency: str,
    ) -> None:
        self.roles = role_infos(roles)
        self.phases = phase_infos(phases)
        self.rate_card = rate_card
        self.default_currency = default_currency

    @classmethod
    async def load(cls, session: AsyncSession, workspace_id: uuid.UUID) -> "Catalogue":
        roles = await repo.list_roles(session, workspace_id)
        phases = await repo.list_phases(session, workspace_id)
        card = await repo.get_approved_rate_card(session, workspace_id)
        return cls(roles, phases, card, get_settings().default_currency)


def build_input(
    estimate: Estimate, tasks: list[WbsTask], catalogue: Catalogue
) -> domain.EstimateInput:
    settings = get_settings()
    card = rate_card_input(catalogue.rate_card)
    return domain.EstimateInput(
        tasks=tuple(tasks),
        roles=catalogue.roles,
        phases=catalogue.phases,
        rate_card=card,
        currency=card.currency if card else estimate.currency or catalogue.default_currency,
        contingency=(
            settings.estimation_contingency_low,
            settings.estimation_contingency_base,
            settings.estimation_contingency_high,
        ),
        start_date=estimate.start_date,
        holidays=domain.parse_holidays(settings.estimation_holidays),
        third_party=tuple(
            domain.ThirdPartyCost(c.description, c.amount, c.currency, c.recurring)
            for c in estimate.third_party_costs
        ),
        discounts=tuple(
            domain.Discount(d.description, d.kind.value, d.value) for d in estimate.discounts
        ),
        allocation={k: Decimal(v) for k, v in estimate.allocation.items()},
        assumptions=tuple(estimate.assumptions),
        exclusions=tuple(estimate.exclusions),
        max_tasks=settings.estimation_max_tasks,
        max_discount_pct=settings.estimation_max_discount_pct,
    )


def apply_calculation(estimate: Estimate, catalogue: Catalogue) -> None:
    """Validates and recalculates in memory; raises 422 with a stable code on invalid input."""
    tasks = [task_to_contract(t) for t in estimate.tasks]
    try:
        result = domain.calculate(build_input(estimate, tasks, catalogue))
    except domain.EstimationInputError as exc:
        raise _domain_error(exc) from exc
    estimate.result = result.model_dump(mode="json")
    estimate.input_hash = result.input_hash
    estimate.estimator_version = result.estimator_version
    estimate.pricing_status = result.status.value
    estimate.currency = result.currency
    estimate.rate_card_id = result.rate_card_id
    estimate.rate_card_version = result.rate_card_version
    estimate.total_base = result.scenarios[1].total
    estimate.updated_at = datetime.now(UTC)  # always bumps the version for the ETag


# --------------------------------------------------------------------------- reads


async def get_current_or_404(
    session: AsyncSession, principal: Principal, prospect_id: uuid.UUID
) -> Estimate:
    estimate = await repo.get_current_estimate(session, principal.workspace_id, prospect_id)
    if estimate is None:
        raise NotFoundError("No estimate yet for this lead", code="estimate_not_found")
    return estimate


async def get_or_404(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Estimate:
    estimate = await repo.get_estimate(
        session, principal.workspace_id, prospect_id, estimate_id, for_update=for_update
    )
    if estimate is None:
        raise NotFoundError("Estimate not found")
    return estimate


# --------------------------------------------------------------------------- edits


async def _edit(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    expected: int,
    mutate: Callable[[Estimate], dict[str, Any]],
    action: str,
    entity_type: str,
) -> Estimate:
    estimate = await get_or_404(session, principal, prospect_id, estimate_id, for_update=True)
    if estimate.state != EstimateState.CURRENT:
        raise ConflictError(
            "This estimate version is superseded; edit the current version",
            code="estimate_superseded",
        )
    if estimate.version != expected:
        raise PreconditionFailedError("This estimate was changed by someone else. Reload.")
    catalogue = await Catalogue.load(session, principal.workspace_id)
    details = mutate(estimate)
    apply_calculation(estimate, catalogue)
    audit.record(
        session,
        principal=principal,
        action=action,
        entity_type=entity_type,
        entity_id=details.pop("entity_id", estimate.id),
        prospect_id=prospect_id,
        details={"estimate_id": str(estimate.id), **details},
    )
    await session.commit()
    return estimate


def _find_task(estimate: Estimate, task_id: uuid.UUID) -> EstimateTask:
    for task in estimate.tasks:
        if task.id == task_id:
            return task
    raise NotFoundError("Task not found")


async def add_task(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    expected: int,
    data: TaskCreate,
) -> Estimate:
    def mutate(estimate: Estimate) -> dict[str, Any]:
        position = max((t.position for t in estimate.tasks), default=-1) + 1
        row = task_row(estimate, WbsTask(**data.model_dump()), position)
        estimate.tasks.append(row)
        return {"entity_id": row.id, "code": row.code}

    return await _edit(
        session, principal, prospect_id, estimate_id, expected, mutate,
        "estimate_task.created", "estimate_task",
    )  # fmt: skip


async def update_task(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    task_id: uuid.UUID,
    expected: int,
    data: TaskUpdate,
) -> Estimate:
    changes = data.model_dump(exclude_unset=True)

    def mutate(estimate: Estimate) -> dict[str, Any]:
        task = _find_task(estimate, task_id)
        for field, value in changes.items():
            setattr(task, field, value)
        task.updated_at = datetime.now(UTC)
        return {"entity_id": task.id, "fields": sorted(changes)}

    return await _edit(
        session, principal, prospect_id, estimate_id, expected, mutate,
        "estimate_task.updated", "estimate_task",
    )  # fmt: skip


async def delete_task(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    task_id: uuid.UUID,
    expected: int,
) -> Estimate:
    def mutate(estimate: Estimate) -> dict[str, Any]:
        task = _find_task(estimate, task_id)
        dependents = sorted(t.code for t in estimate.tasks if task.code in t.depends_on)
        if dependents:
            raise ConflictError(
                f"Remove the dependency from {', '.join(dependents)} first",
                code="task_has_dependents",
            )
        estimate.tasks.remove(task)
        return {"entity_id": task.id, "code": task.code}

    return await _edit(
        session, principal, prospect_id, estimate_id, expected, mutate,
        "estimate_task.deleted", "estimate_task",
    )  # fmt: skip


async def update_estimate(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    expected: int,
    data: EstimateUpdate,
) -> Estimate:
    changes = data.model_dump(exclude_unset=True)

    def mutate(estimate: Estimate) -> dict[str, Any]:
        for field, value in changes.items():
            if field == "allocation":
                value = {k: str(v) for k, v in value.items()}
            setattr(estimate, field, value)
        return {"fields": sorted(changes)}

    return await _edit(
        session, principal, prospect_id, estimate_id, expected, mutate,
        "estimate.updated", "estimate",
    )  # fmt: skip


async def add_third_party_cost(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    expected: int,
    data: ThirdPartyCostIn,
) -> Estimate:
    def mutate(estimate: Estimate) -> dict[str, Any]:
        if len(estimate.third_party_costs) >= MAX_THIRD_PARTY:
            raise AppError("Too many third-party costs", code="too_many_lines")
        row = EstimateThirdPartyCost(
            id=uuid.uuid4(),
            workspace_id=estimate.workspace_id,
            estimate_id=estimate.id,
            description=data.description,
            amount=data.amount,
            currency=data.currency or estimate.currency,
            recurring=data.recurring,
        )
        estimate.third_party_costs.append(row)
        return {"entity_id": row.id}

    return await _edit(
        session, principal, prospect_id, estimate_id, expected, mutate,
        "estimate_third_party_cost.created", "estimate_third_party_cost",
    )  # fmt: skip


async def delete_third_party_cost(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    cost_id: uuid.UUID,
    expected: int,
) -> Estimate:
    def mutate(estimate: Estimate) -> dict[str, Any]:
        row = next((c for c in estimate.third_party_costs if c.id == cost_id), None)
        if row is None:
            raise NotFoundError("Third-party cost not found")
        estimate.third_party_costs.remove(row)
        return {"entity_id": row.id}

    return await _edit(
        session, principal, prospect_id, estimate_id, expected, mutate,
        "estimate_third_party_cost.deleted", "estimate_third_party_cost",
    )  # fmt: skip


async def add_discount(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    expected: int,
    data: DiscountIn,
) -> Estimate:
    if data.kind == DiscountKind.PERCENT and data.value > 1:
        raise EstimateInputError(
            "Percent discounts are fractions (0.05 = 5%)", code="invalid_discount"
        )

    def mutate(estimate: Estimate) -> dict[str, Any]:
        if len(estimate.discounts) >= MAX_DISCOUNTS:
            raise AppError("Too many discounts", code="too_many_lines")
        row = EstimateDiscount(
            id=uuid.uuid4(),
            workspace_id=estimate.workspace_id,
            estimate_id=estimate.id,
            description=data.description,
            kind=data.kind,
            value=data.value,
        )
        estimate.discounts.append(row)
        return {"entity_id": row.id, "kind": data.kind.value}

    return await _edit(
        session, principal, prospect_id, estimate_id, expected, mutate,
        "estimate_discount.created", "estimate_discount",
    )  # fmt: skip


async def delete_discount(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    discount_id: uuid.UUID,
    expected: int,
) -> Estimate:
    def mutate(estimate: Estimate) -> dict[str, Any]:
        row = next((d for d in estimate.discounts if d.id == discount_id), None)
        if row is None:
            raise NotFoundError("Discount not found")
        estimate.discounts.remove(row)
        return {"entity_id": row.id}

    return await _edit(
        session, principal, prospect_id, estimate_id, expected, mutate,
        "estimate_discount.deleted", "estimate_discount",
    )  # fmt: skip


# --------------------------------------------------------------------------- new versions


async def create_version(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    previous: Estimate | None,
    draft: WbsDraft | None,
    catalogue: Catalogue,
    created_by: uuid.UUID | None,
    analysis_run_id: uuid.UUID | None = None,
    source_job_id: uuid.UUID | None = None,
) -> Estimate:
    """Supersedes `previous` (caller holds the prospect lock) and adds the next version.

    With `draft`, the WBS comes from the draft; otherwise it is copied from `previous`.
    Commercial inputs (start date, allocation, costs, discounts, notes) carry over.
    """
    if previous is not None:
        previous.state = EstimateState.SUPERSEDED
        previous.updated_at = datetime.now(UTC)
        await session.flush()  # free the one-current-version slot first
    estimate = Estimate(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        prospect_id=prospect_id,
        version_number=await repo.next_estimate_version(session, prospect_id),
        state=EstimateState.CURRENT,
        source=draft.source if draft else (previous.source if previous else "manual"),
        analysis_run_id=analysis_run_id or (previous.analysis_run_id if previous else None),
        source_job_id=source_job_id,
        start_date=previous.start_date if previous else next_monday(datetime.now(UTC).date()),
        allocation=dict(previous.allocation) if previous else {},
        assumptions=(
            list(draft.assumptions) if draft else list(previous.assumptions if previous else [])
        ),
        exclusions=(
            list(draft.exclusions) if draft else list(previous.exclusions if previous else [])
        ),
        currency=previous.currency if previous else catalogue.default_currency,
        created_by=created_by,
    )
    tasks = (
        list(draft.tasks)
        if draft
        else [task_to_contract(t) for t in previous.tasks]
        if previous
        else []
    )
    estimate.tasks = [task_row(estimate, t, i) for i, t in enumerate(tasks)]
    estimate.third_party_costs = [
        EstimateThirdPartyCost(
            workspace_id=workspace_id,
            estimate_id=estimate.id,
            description=c.description,
            amount=c.amount,
            currency=c.currency,
            recurring=c.recurring,
        )
        for c in (previous.third_party_costs if previous else [])
    ]
    estimate.discounts = [
        EstimateDiscount(
            workspace_id=workspace_id,
            estimate_id=estimate.id,
            description=d.description,
            kind=d.kind,
            value=d.value,
        )
        for d in (previous.discounts if previous else [])
    ]
    apply_calculation(estimate, catalogue)
    session.add(estimate)
    return estimate


async def recalculate(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    expected: int,
) -> Estimate:
    prospect = await prospect_repo.get_prospect(
        session, principal.workspace_id, prospect_id, for_update=True
    )
    if prospect is None:
        raise NotFoundError("Estimate not found")
    previous = await get_or_404(session, principal, prospect_id, estimate_id, for_update=True)
    if previous.state != EstimateState.CURRENT:
        raise ConflictError(
            "This estimate version is superseded; recalculate the current version",
            code="estimate_superseded",
        )
    if previous.version != expected:
        raise PreconditionFailedError("This estimate was changed by someone else. Reload.")
    catalogue = await Catalogue.load(session, principal.workspace_id)
    estimate = await create_version(
        session,
        workspace_id=principal.workspace_id,
        prospect_id=prospect_id,
        previous=previous,
        draft=None,
        catalogue=catalogue,
        created_by=principal.user_id,
    )
    audit.record(
        session,
        principal=principal,
        action="estimate.recalculated",
        entity_type="estimate",
        entity_id=estimate.id,
        prospect_id=prospect_id,
        details={
            "previous_id": str(previous.id),
            "version_number": estimate.version_number,
            "pricing_status": estimate.pricing_status,
        },
    )
    await session.commit()
    return estimate


# --------------------------------------------------------------------------- draft job


async def request_draft(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    body: DraftRequest,
    idempotency_key: str | None,
) -> JobAccepted:
    async def action() -> JobAccepted:
        prospect = await prospect_repo.get_prospect(session, principal.workspace_id, prospect_id)
        if prospect is None:
            raise NotFoundError("Prospect not found")
        job: Job = jobs.create_job(
            session,
            workspace_id=principal.workspace_id,
            job_type="estimate_draft",
            task_name=DRAFT_TASK,
            queue=DRAFT_QUEUE,
            prospect_id=prospect_id,
            created_by=principal.user_id,
            payload={"mode": body.mode, "user_id": str(principal.user_id)},
        )
        audit.record(
            session,
            principal=principal,
            action="estimate.draft_requested",
            entity_type="job",
            entity_id=job.id,
            prospect_id=prospect_id,
            details={"mode": body.mode},
        )
        return JobAccepted(job_id=job.id, status=job.status)

    return await run_idempotent(
        session,
        principal,
        scope=f"estimate_draft:{prospect_id}",
        key=idempotency_key,
        body=body,
        response_model=JobAccepted,
        action=action,
    )
