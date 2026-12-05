import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response

from app.api.deps import ExpectedVersion, LimiterDep, SessionDep, etag, require
from app.core.permissions import Permission
from app.core.principal import Principal
from app.models.estimation import Estimate, EstimateState
from app.repositories import estimation as repo
from app.repositories.pagination import split_page
from app.schemas.common import Page
from app.schemas.estimation import (
    DiscountIn,
    DraftRequest,
    EstimateDetail,
    EstimateSummary,
    EstimateUpdate,
    RoleOut,
    TaskCreate,
    TaskUpdate,
    ThirdPartyCostIn,
)
from app.schemas.jobs import JobAccepted
from app.services import estimation as service
from app.services.rate_limit import enforce

router = APIRouter(tags=["estimation"])
Reader = Annotated[Principal, Depends(require(Permission.PROSPECT_READ))]
CatalogReader = Annotated[Principal, Depends(require(Permission.CATALOG_READ))]
Editor = Annotated[Principal, Depends(require(Permission.ESTIMATE_EDIT))]
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=128)]
BASE = "/prospects/{prospect_id}/estimates"


async def _detail(
    session: SessionDep, principal: Principal, estimate: Estimate, response: Response
) -> EstimateDetail:
    detail = EstimateDetail.model_validate(estimate)
    if estimate.state == EstimateState.CURRENT:
        approved = await repo.approved_rate_card_id(session, principal.workspace_id)
        detail.rate_card_outdated = approved != estimate.rate_card_id
    response.headers["ETag"] = etag(estimate.version)
    return detail


@router.get("/estimation/roles", response_model=Page[RoleOut])
async def list_roles(principal: CatalogReader, session: SessionDep) -> Page[RoleOut]:
    roles = await repo.list_roles(session, principal.workspace_id)
    return Page(items=[RoleOut.model_validate(r) for r in roles])


@router.post(f"{BASE}/draft", response_model=JobAccepted, status_code=202)
async def draft_estimate(
    prospect_id: uuid.UUID,
    principal: Editor,
    session: SessionDep,
    limiter: LimiterDep,
    idempotency_key: IdempotencyKey = None,
    body: DraftRequest | None = None,
) -> JobAccepted:
    await enforce(limiter, f"estimate-draft:{principal.user_id}", limit=20, window_seconds=600)
    return await service.request_draft(
        session, principal, prospect_id, body or DraftRequest(), idempotency_key
    )


@router.get(f"{BASE}/current", response_model=EstimateDetail)
async def get_current(
    prospect_id: uuid.UUID, principal: Reader, session: SessionDep, response: Response
) -> EstimateDetail:
    estimate = await service.get_current_or_404(session, principal, prospect_id)
    return await _detail(session, principal, estimate, response)


@router.get(BASE, response_model=Page[EstimateSummary])
async def list_versions(
    prospect_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[EstimateSummary]:
    rows = await repo.list_estimates(
        session, principal.workspace_id, prospect_id, cursor=cursor, limit=limit
    )
    items, next_cursor = split_page(rows, limit)
    return Page(items=[EstimateSummary.model_validate(e) for e in items], next_cursor=next_cursor)


@router.get(BASE + "/{estimate_id}", response_model=EstimateDetail)
async def get_version(
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    response: Response,
) -> EstimateDetail:
    estimate = await service.get_or_404(session, principal, prospect_id, estimate_id)
    return await _detail(session, principal, estimate, response)


@router.patch(BASE + "/{estimate_id}", response_model=EstimateDetail)
async def update_estimate(
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    body: EstimateUpdate,
    version: ExpectedVersion,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> EstimateDetail:
    estimate = await service.update_estimate(
        session, principal, prospect_id, estimate_id, version, body
    )
    return await _detail(session, principal, estimate, response)


@router.post(BASE + "/{estimate_id}/recalculate", response_model=EstimateDetail, status_code=201)
async def recalculate(
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    version: ExpectedVersion,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> EstimateDetail:
    estimate = await service.recalculate(session, principal, prospect_id, estimate_id, version)
    return await _detail(session, principal, estimate, response)


@router.post(BASE + "/{estimate_id}/tasks", response_model=EstimateDetail, status_code=201)
async def add_task(
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    body: TaskCreate,
    version: ExpectedVersion,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> EstimateDetail:
    estimate = await service.add_task(session, principal, prospect_id, estimate_id, version, body)
    return await _detail(session, principal, estimate, response)


@router.patch(BASE + "/{estimate_id}/tasks/{task_id}", response_model=EstimateDetail)
async def update_task(
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    task_id: uuid.UUID,
    body: TaskUpdate,
    version: ExpectedVersion,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> EstimateDetail:
    estimate = await service.update_task(
        session, principal, prospect_id, estimate_id, task_id, version, body
    )
    return await _detail(session, principal, estimate, response)


@router.delete(BASE + "/{estimate_id}/tasks/{task_id}", response_model=EstimateDetail)
async def delete_task(
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    task_id: uuid.UUID,
    version: ExpectedVersion,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> EstimateDetail:
    estimate = await service.delete_task(
        session, principal, prospect_id, estimate_id, task_id, version
    )
    return await _detail(session, principal, estimate, response)


@router.post(
    BASE + "/{estimate_id}/third-party-costs", response_model=EstimateDetail, status_code=201
)
async def add_third_party_cost(
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    body: ThirdPartyCostIn,
    version: ExpectedVersion,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> EstimateDetail:
    estimate = await service.add_third_party_cost(
        session, principal, prospect_id, estimate_id, version, body
    )
    return await _detail(session, principal, estimate, response)


@router.delete(BASE + "/{estimate_id}/third-party-costs/{cost_id}", response_model=EstimateDetail)
async def delete_third_party_cost(
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    cost_id: uuid.UUID,
    version: ExpectedVersion,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> EstimateDetail:
    estimate = await service.delete_third_party_cost(
        session, principal, prospect_id, estimate_id, cost_id, version
    )
    return await _detail(session, principal, estimate, response)


@router.post(BASE + "/{estimate_id}/discounts", response_model=EstimateDetail, status_code=201)
async def add_discount(
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    body: DiscountIn,
    version: ExpectedVersion,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> EstimateDetail:
    estimate = await service.add_discount(
        session, principal, prospect_id, estimate_id, version, body
    )
    return await _detail(session, principal, estimate, response)


@router.delete(BASE + "/{estimate_id}/discounts/{discount_id}", response_model=EstimateDetail)
async def delete_discount(
    prospect_id: uuid.UUID,
    estimate_id: uuid.UUID,
    discount_id: uuid.UUID,
    version: ExpectedVersion,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> EstimateDetail:
    estimate = await service.delete_discount(
        session, principal, prospect_id, estimate_id, discount_id, version
    )
    return await _detail(session, principal, estimate, response)
