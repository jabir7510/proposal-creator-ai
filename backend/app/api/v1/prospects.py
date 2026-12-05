import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import ExpectedVersion, SessionDep, etag, require
from app.core.permissions import Permission
from app.core.principal import Principal
from app.models.prospects import LeadSource, ProspectStatus
from app.repositories import prospects as repo
from app.repositories.pagination import split_page
from app.schemas.common import Page
from app.schemas.prospects import (
    ContactIn,
    ContactOut,
    ContactUpdate,
    DashboardSummary,
    ProspectCreate,
    ProspectDetail,
    ProspectSummary,
    ProspectUpdate,
)
from app.services import audit
from app.services import prospects as service

router = APIRouter(tags=["prospects"])
Reader = Annotated[Principal, Depends(require(Permission.PROSPECT_READ))]
Writer = Annotated[Principal, Depends(require(Permission.PROSPECT_WRITE))]


@router.post("/prospects", response_model=ProspectDetail, status_code=201)
async def create_prospect(
    body: ProspectCreate, principal: Writer, session: SessionDep, response: Response
) -> ProspectDetail:
    prospect = await service.create_prospect(
        session,
        workspace_id=principal.workspace_id,
        data=body,
        lead_source=LeadSource.MANUAL,
        principal=principal,
    )
    prospect = await service.get_or_404(session, principal, prospect.id, with_contacts=True)
    response.headers["ETag"] = etag(prospect.version)
    return ProspectDetail.model_validate(prospect)


@router.get("/prospects", response_model=Page[ProspectSummary])
async def list_prospects(
    principal: Reader,
    session: SessionDep,
    status: ProspectStatus | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[ProspectSummary]:
    rows = await repo.list_prospects(
        session,
        principal.workspace_id,
        status=status,
        search=q.strip() if q else None,
        cursor=cursor,
        limit=limit,
    )
    items, next_cursor = split_page(rows, limit)
    return Page(items=[ProspectSummary.model_validate(p) for p in items], next_cursor=next_cursor)


@router.get("/prospects/{prospect_id}", response_model=ProspectDetail)
async def get_prospect(
    prospect_id: uuid.UUID, principal: Reader, session: SessionDep, response: Response
) -> ProspectDetail:
    prospect = await service.get_or_404(session, principal, prospect_id, with_contacts=True)
    detail = ProspectDetail.model_validate(prospect)
    audit.record(
        session,
        principal=principal,
        action="prospect.viewed",
        entity_type="prospect",
        entity_id=prospect_id,
        prospect_id=prospect_id,
    )
    await session.commit()
    response.headers["ETag"] = etag(detail.version)
    return detail


@router.patch("/prospects/{prospect_id}", response_model=ProspectDetail)
async def update_prospect(
    prospect_id: uuid.UUID,
    body: ProspectUpdate,
    version: ExpectedVersion,
    principal: Writer,
    session: SessionDep,
    response: Response,
) -> ProspectDetail:
    await service.update_prospect(session, principal, prospect_id, version, body)
    prospect = await service.get_or_404(session, principal, prospect_id, with_contacts=True)
    response.headers["ETag"] = etag(prospect.version)
    return ProspectDetail.model_validate(prospect)


@router.post("/prospects/{prospect_id}/contacts", response_model=ContactOut, status_code=201)
async def add_contact(
    prospect_id: uuid.UUID, body: ContactIn, principal: Writer, session: SessionDep
) -> ContactOut:
    contact = await service.add_contact(session, principal, prospect_id, body)
    return ContactOut.model_validate(contact)


@router.patch("/prospects/{prospect_id}/contacts/{contact_id}", response_model=ContactOut)
async def update_contact(
    prospect_id: uuid.UUID,
    contact_id: uuid.UUID,
    body: ContactUpdate,
    principal: Writer,
    session: SessionDep,
) -> ContactOut:
    contact = await service.update_contact(session, principal, prospect_id, contact_id, body)
    return ContactOut.model_validate(contact)


@router.get("/dashboard/summary", response_model=DashboardSummary)
async def dashboard(principal: Reader, session: SessionDep) -> DashboardSummary:
    counts = await repo.count_by_status(session, principal.workspace_id)
    recent = await repo.list_prospects(
        session, principal.workspace_id, status=None, search=None, cursor=None, limit=5
    )
    recent = recent[:5]
    return DashboardSummary(
        total_prospects=sum(counts.values()),
        prospects_by_status={ProspectStatus(k): v for k, v in counts.items()},
        recent_prospects=[ProspectSummary.model_validate(p) for p in recent],
    )
