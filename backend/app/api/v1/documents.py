import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query

from app.api.deps import LimiterDep, SessionDep, SettingsDep, require
from app.core.permissions import Permission
from app.core.principal import Principal
from app.providers.storage import ObjectStorage, get_storage
from app.repositories import documents as repo
from app.repositories.pagination import split_page
from app.schemas.common import Page
from app.schemas.documents import (
    CompleteUploadRequest,
    CrawlPageOut,
    CrawlRequest,
    DocumentOut,
    DownloadUrl,
    PresignRequest,
    PresignResponse,
)
from app.schemas.jobs import JobAccepted
from app.services import crawl as crawl_service
from app.services import documents as service
from app.services import prospects as prospect_service
from app.services.rate_limit import enforce

router = APIRouter(tags=["documents"])
Reader = Annotated[Principal, Depends(require(Permission.PROSPECT_READ))]
Writer = Annotated[Principal, Depends(require(Permission.DOCUMENT_WRITE))]
StorageDep = Annotated[ObjectStorage, Depends(get_storage)]
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=128)]
JOBS_PER_MINUTE = 60


async def _limit_jobs(limiter: LimiterDep, principal: Principal) -> None:
    await enforce(limiter, f"jobs:{principal.user_id}", JOBS_PER_MINUTE, 60)


@router.post(
    "/prospects/{prospect_id}/uploads/presign", response_model=PresignResponse, status_code=201
)
async def presign_upload(
    prospect_id: uuid.UUID,
    body: PresignRequest,
    principal: Writer,
    session: SessionDep,
    settings: SettingsDep,
    storage: StorageDep,
    limiter: LimiterDep,
) -> PresignResponse:
    await _limit_jobs(limiter, principal)
    return await service.request_upload(session, principal, prospect_id, body, settings, storage)


@router.post(
    "/prospects/{prospect_id}/uploads/complete", response_model=JobAccepted, status_code=202
)
async def complete_upload(
    prospect_id: uuid.UUID,
    body: CompleteUploadRequest,
    principal: Writer,
    session: SessionDep,
    storage: StorageDep,
    limiter: LimiterDep,
    idempotency_key: IdempotencyKey = None,
) -> JobAccepted:
    await _limit_jobs(limiter, principal)
    return await service.complete_upload(
        session, principal, prospect_id, body, idempotency_key, storage
    )


@router.get("/prospects/{prospect_id}/documents", response_model=Page[DocumentOut])
async def list_documents(
    prospect_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[DocumentOut]:
    # The prospect check keeps "other workspace" and "missing" identical (404).
    await prospect_service.get_or_404(session, principal, prospect_id)
    rows = await repo.list_documents(
        session, principal.workspace_id, prospect_id, cursor=cursor, limit=limit
    )
    items, next_cursor = split_page(rows, limit)
    return Page(items=[DocumentOut.model_validate(d) for d in items], next_cursor=next_cursor)


@router.get("/prospects/{prospect_id}/documents/{document_id}", response_model=DocumentOut)
async def get_document(
    prospect_id: uuid.UUID, document_id: uuid.UUID, principal: Reader, session: SessionDep
) -> DocumentOut:
    return DocumentOut.model_validate(
        await service.get_or_404(session, principal, prospect_id, document_id)
    )


@router.post(
    "/prospects/{prospect_id}/documents/{document_id}/download-url", response_model=DownloadUrl
)
async def document_download_url(
    prospect_id: uuid.UUID,
    document_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    storage: StorageDep,
) -> DownloadUrl:
    """POST because it writes an audit row (`document.downloaded`)."""
    return await service.download_url(session, principal, prospect_id, document_id, storage)


@router.delete(
    "/prospects/{prospect_id}/documents/{document_id}", response_model=JobAccepted, status_code=202
)
async def delete_document(
    prospect_id: uuid.UUID, document_id: uuid.UUID, principal: Writer, session: SessionDep
) -> JobAccepted:
    return await service.delete_document(session, principal, prospect_id, document_id)


@router.post("/prospects/{prospect_id}/crawl-jobs", response_model=JobAccepted, status_code=202)
async def start_crawl(
    prospect_id: uuid.UUID,
    principal: Writer,
    session: SessionDep,
    settings: SettingsDep,
    limiter: LimiterDep,
    body: CrawlRequest | None = None,
    idempotency_key: IdempotencyKey = None,
) -> JobAccepted:
    await _limit_jobs(limiter, principal)
    return await crawl_service.start_crawl(
        session, principal, prospect_id, body or CrawlRequest(), idempotency_key, settings
    )


@router.get("/prospects/{prospect_id}/crawl-pages", response_model=Page[CrawlPageOut])
async def list_crawl_pages(
    prospect_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    job_id: uuid.UUID | None = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[CrawlPageOut]:
    await prospect_service.get_or_404(session, principal, prospect_id)
    rows = await repo.list_crawl_pages(
        session, principal.workspace_id, prospect_id, job_id=job_id, cursor=cursor, limit=limit
    )
    items, next_cursor = split_page(rows, limit)
    return Page(items=[CrawlPageOut.model_validate(p) for p in items], next_cursor=next_cursor)
