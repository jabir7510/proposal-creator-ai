import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Path, Query, Response

from app.api.deps import ExpectedVersion, LimiterDep, SessionDep, etag, require
from app.core.errors import NotFoundError
from app.core.permissions import Permission
from app.core.principal import Principal
from app.models.proposals import Proposal, ProposalRevision
from app.repositories import proposals as repo
from app.repositories import prospects as prospect_repo
from app.repositories.pagination import split_page
from app.schemas.common import Page
from app.schemas.jobs import JobAccepted
from app.schemas.proposals import (
    ArtifactSet,
    ProposalCreate,
    ProposalDetail,
    ProposalDraftEdit,
    ProposalOut,
    RenderRequest,
    RevisionDetail,
    RevisionSummary,
)
from app.services import proposals as service
from app.services.idempotency import run_idempotent
from app.services.rate_limit import enforce

router = APIRouter(tags=["proposals"])
Reader = Annotated[Principal, Depends(require(Permission.PROPOSAL_READ))]
Editor = Annotated[Principal, Depends(require(Permission.PROPOSAL_EDIT))]
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key")]


def _detail(proposal: Proposal, revision: ProposalRevision, response: Response) -> ProposalDetail:
    response.headers["ETag"] = etag(proposal.version)
    return ProposalDetail.model_validate(
        {
            **ProposalOut.model_validate(proposal).model_dump(),
            "current_revision": RevisionDetail.model_validate(revision),
        }
    )


@router.post("/prospects/{prospect_id}/proposals", response_model=ProposalDetail, status_code=201)
async def create_proposal(
    prospect_id: uuid.UUID,
    body: ProposalCreate,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> ProposalDetail:
    proposal, revision = await service.create_proposal(session, principal, prospect_id, body)
    return _detail(proposal, revision, response)


@router.get("/prospects/{prospect_id}/proposals", response_model=Page[ProposalOut])
async def list_proposals(
    prospect_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[ProposalOut]:
    if await prospect_repo.get_prospect(session, principal.workspace_id, prospect_id) is None:
        raise NotFoundError("Prospect not found")
    rows = await repo.list_proposals(
        session, principal.workspace_id, prospect_id, cursor=cursor, limit=limit
    )
    items, next_cursor = split_page(rows, limit)
    return Page(items=[ProposalOut.model_validate(p) for p in items], next_cursor=next_cursor)


@router.get("/proposals/{proposal_id}", response_model=ProposalDetail)
async def get_proposal(
    proposal_id: uuid.UUID, principal: Reader, session: SessionDep, response: Response
) -> ProposalDetail:
    proposal, revision = await service.get_detail(session, principal, proposal_id)
    return _detail(proposal, revision, response)


@router.patch("/proposals/{proposal_id}/draft", response_model=ProposalDetail)
async def edit_draft(
    proposal_id: uuid.UUID,
    body: ProposalDraftEdit,
    version: ExpectedVersion,
    principal: Editor,
    session: SessionDep,
    response: Response,
) -> ProposalDetail:
    proposal, revision = await service.edit_draft(session, principal, proposal_id, version, body)
    return _detail(proposal, revision, response)


@router.get("/proposals/{proposal_id}/revisions", response_model=Page[RevisionSummary])
async def list_revisions(
    proposal_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[RevisionSummary]:
    await service.get_or_404(session, principal, proposal_id)
    rows = await repo.list_revisions(
        session, principal.workspace_id, proposal_id, cursor=cursor, limit=limit
    )
    items, next_cursor = split_page(rows, limit)
    return Page(items=[RevisionSummary.model_validate(r) for r in items], next_cursor=next_cursor)


@router.get("/proposals/{proposal_id}/revisions/{number}", response_model=RevisionDetail)
async def get_revision(
    proposal_id: uuid.UUID,
    number: Annotated[int, Path(ge=1, le=1_000_000)],
    principal: Reader,
    session: SessionDep,
) -> RevisionDetail:
    revision = await service.get_revision_or_404(session, principal, proposal_id, number)
    return RevisionDetail.model_validate(revision)


@router.post(
    "/proposals/{proposal_id}/generate-artifacts", response_model=JobAccepted, status_code=202
)
async def generate_artifacts(
    proposal_id: uuid.UUID,
    principal: Editor,
    session: SessionDep,
    limiter: LimiterDep,
    idempotency_key: IdempotencyKey = None,
    body: RenderRequest | None = None,
) -> JobAccepted:
    await enforce(limiter, f"jobs:render:{principal.user_id}", limit=30, window_seconds=3600)
    data = body or RenderRequest()
    return await run_idempotent(
        session,
        principal,
        scope=f"proposal.render:{proposal_id}",
        key=idempotency_key,
        body=data,
        response_model=JobAccepted,
        action=lambda: service.request_render(session, principal, proposal_id, data),
    )


@router.get("/proposals/{proposal_id}/artifacts", response_model=ArtifactSet)
async def list_artifacts(
    proposal_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    revision_number: Annotated[int | None, Query(ge=1)] = None,
) -> ArtifactSet:
    return await service.artifact_links(session, principal, proposal_id, revision_number)
