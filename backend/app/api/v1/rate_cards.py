import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import ExpectedVersion, SessionDep, etag, require
from app.core.permissions import Permission
from app.core.principal import Principal
from app.models.estimation import RateCard, RateCardStatus
from app.repositories import estimation as repo
from app.repositories.pagination import split_page
from app.schemas.common import Page
from app.schemas.estimation import RateCardCreate, RateCardDetail, RateCardSummary, RateCardUpdate
from app.services import rate_cards as service

router = APIRouter(prefix="/admin/rate-cards", tags=["rate-cards"])
Manager = Annotated[Principal, Depends(require(Permission.RATE_CARD_MANAGE))]


async def _detail(
    session: SessionDep, principal: Principal, card: RateCard, response: Response
) -> RateCardDetail:
    # Re-read so server-side timestamps and lines are fresh after the commit.
    card = await service.get_or_404(session, principal, card.id)
    response.headers["ETag"] = etag(card.version)
    return RateCardDetail.model_validate(card)


@router.get("", response_model=Page[RateCardSummary])
async def list_rate_cards(
    principal: Manager,
    session: SessionDep,
    status: RateCardStatus | None = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[RateCardSummary]:
    rows = await repo.list_rate_cards(
        session, principal.workspace_id, status=status, cursor=cursor, limit=limit
    )
    items, next_cursor = split_page(rows, limit)
    return Page(items=[RateCardSummary.model_validate(c) for c in items], next_cursor=next_cursor)


@router.post("", response_model=RateCardDetail, status_code=201)
async def create_rate_card(
    body: RateCardCreate, principal: Manager, session: SessionDep, response: Response
) -> RateCardDetail:
    card = await service.create(session, principal, body)
    return await _detail(session, principal, card, response)


@router.get("/{rate_card_id}", response_model=RateCardDetail)
async def get_rate_card(
    rate_card_id: uuid.UUID, principal: Manager, session: SessionDep, response: Response
) -> RateCardDetail:
    card = await service.get_or_404(session, principal, rate_card_id)
    response.headers["ETag"] = etag(card.version)
    return RateCardDetail.model_validate(card)


@router.patch("/{rate_card_id}", response_model=RateCardDetail)
async def update_rate_card(
    rate_card_id: uuid.UUID,
    body: RateCardUpdate,
    version: ExpectedVersion,
    principal: Manager,
    session: SessionDep,
    response: Response,
) -> RateCardDetail:
    card = await service.update(session, principal, rate_card_id, version, body)
    return await _detail(session, principal, card, response)


@router.post("/{rate_card_id}/approve", response_model=RateCardDetail)
async def approve_rate_card(
    rate_card_id: uuid.UUID,
    version: ExpectedVersion,
    principal: Manager,
    session: SessionDep,
    response: Response,
) -> RateCardDetail:
    card = await service.approve(session, principal, rate_card_id, version)
    return await _detail(session, principal, card, response)


@router.post("/{rate_card_id}/retire", response_model=RateCardDetail)
async def retire_rate_card(
    rate_card_id: uuid.UUID,
    version: ExpectedVersion,
    principal: Manager,
    session: SessionDep,
    response: Response,
) -> RateCardDetail:
    card = await service.retire(session, principal, rate_card_id, version)
    return await _detail(session, principal, card, response)


@router.post("/{rate_card_id}/new-version", response_model=RateCardDetail, status_code=201)
async def new_rate_card_version(
    rate_card_id: uuid.UUID, principal: Manager, session: SessionDep, response: Response
) -> RateCardDetail:
    card = await service.new_version(session, principal, rate_card_id)
    return await _detail(session, principal, card, response)


@router.delete("/{rate_card_id}", status_code=204)
async def delete_rate_card(
    rate_card_id: uuid.UUID, version: ExpectedVersion, principal: Manager, session: SessionDep
) -> Response:
    await service.delete_draft(session, principal, rate_card_id, version)
    return Response(status_code=204)
