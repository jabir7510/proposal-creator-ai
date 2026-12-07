import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response

from app.api.deps import ExpectedVersion, LimiterDep, SessionDep, etag, require
from app.core.permissions import Permission
from app.core.principal import Principal
from app.models.knowledge import CapabilityStatus
from app.repositories.pagination import split_page
from app.schemas.common import Page
from app.schemas.jobs import JobAccepted
from app.schemas.knowledge import (
    CapabilityCreate,
    CapabilityOut,
    CapabilityReview,
    CapabilityScrapeRequest,
    CapabilityUpdate,
)
from app.services import capabilities as service
from app.services import catalog_scrape
from app.services.idempotency import run_idempotent
from app.services.rate_limit import enforce

router = APIRouter(prefix="/admin/capabilities", tags=["capabilities"])
Reader = Annotated[Principal, Depends(require(Permission.CATALOG_READ))]
Manager = Annotated[Principal, Depends(require(Permission.CATALOG_MANAGE))]


@router.get("", response_model=Page[CapabilityOut])
async def list_capabilities(
    principal: Reader,
    session: SessionDep,
    status: CapabilityStatus | None = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[CapabilityOut]:
    stmt = service.list_stmt(principal.workspace_id, status, cursor, limit)
    rows = list((await session.scalars(stmt)).all())
    items, next_cursor = split_page(rows, limit)
    return Page(items=[CapabilityOut.model_validate(c) for c in items], next_cursor=next_cursor)


@router.post("", response_model=CapabilityOut, status_code=201)
async def create_capability(
    body: CapabilityCreate, principal: Manager, session: SessionDep, response: Response
) -> CapabilityOut:
    capability = await service.create(session, principal, body)
    response.headers["ETag"] = etag(capability.version)
    return CapabilityOut.model_validate(capability)


@router.post("/import-jobs", response_model=JobAccepted, status_code=202)
async def import_capabilities(
    principal: Manager,
    session: SessionDep,
    limiter: LimiterDep,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> JobAccepted:
    await enforce(
        limiter, f"jobs:catalog-import:{principal.user_id}", limit=10, window_seconds=3600
    )

    async def action() -> JobAccepted:
        job = service.create_import_job(session, principal)
        return JobAccepted(job_id=job.id, status=job.status)

    return await run_idempotent(
        session,
        principal,
        scope="catalog-import:create",
        key=idempotency_key,
        body={},
        response_model=JobAccepted,
        action=action,
    )


@router.post("/scrape-jobs", response_model=JobAccepted, status_code=202)
async def scrape_capabilities(
    principal: Manager,
    session: SessionDep,
    limiter: LimiterDep,
    body: CapabilityScrapeRequest | None = None,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> JobAccepted:
    await enforce(
        limiter, f"jobs:catalog-scrape:{principal.user_id}", limit=10, window_seconds=3600
    )
    request = body or CapabilityScrapeRequest()

    async def action() -> JobAccepted:
        job = catalog_scrape.create_scrape_job(session, principal, request)
        return JobAccepted(job_id=job.id, status=job.status)

    return await run_idempotent(
        session,
        principal,
        scope="catalog-scrape:create",
        key=idempotency_key,
        body=request.model_dump(mode="json"),
        response_model=JobAccepted,
        action=action,
    )


@router.get("/{capability_id}", response_model=CapabilityOut)
async def get_capability(
    capability_id: uuid.UUID, principal: Reader, session: SessionDep, response: Response
) -> CapabilityOut:
    capability = await service.get_or_404(session, principal, capability_id)
    response.headers["ETag"] = etag(capability.version)
    return CapabilityOut.model_validate(capability)


@router.patch("/{capability_id}", response_model=CapabilityOut)
async def update_capability(
    capability_id: uuid.UUID,
    body: CapabilityUpdate,
    version: ExpectedVersion,
    principal: Manager,
    session: SessionDep,
    response: Response,
) -> CapabilityOut:
    capability = await service.update(session, principal, capability_id, version, body)
    response.headers["ETag"] = etag(capability.version)
    return CapabilityOut.model_validate(capability)


@router.post("/{capability_id}/review", response_model=CapabilityOut)
async def review_capability(
    capability_id: uuid.UUID,
    body: CapabilityReview,
    version: ExpectedVersion,
    principal: Manager,
    session: SessionDep,
    response: Response,
) -> CapabilityOut:
    capability = await service.review(session, principal, capability_id, version, body)
    response.headers["ETag"] = etag(capability.version)
    return CapabilityOut.model_validate(capability)
