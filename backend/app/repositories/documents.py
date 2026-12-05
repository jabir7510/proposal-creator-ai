"""Document and crawl-page queries. Every function takes the caller's workspace ID."""

import uuid

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.crawl import CrawlPage, CrawlPageStatus
from app.models.documents import Document, DocumentStatus
from app.repositories.pagination import apply_keyset

_NOT_COUNTED = (DocumentStatus.REJECTED, DocumentStatus.FAILED)


async def get_document(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    document_id: uuid.UUID,
    *,
    prospect_id: uuid.UUID | None = None,
    for_update: bool = False,
    include_deleted: bool = False,
) -> Document | None:
    stmt = select(Document).where(Document.workspace_id == workspace_id, Document.id == document_id)
    if prospect_id is not None:
        stmt = stmt.where(Document.prospect_id == prospect_id)
    if not include_deleted:
        stmt = stmt.where(Document.deleted_at.is_(None))
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def list_documents(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    *,
    cursor: str | None,
    limit: int,
) -> list[Document]:
    stmt: Select[Document] = select(Document).where(
        Document.workspace_id == workspace_id,
        Document.prospect_id == prospect_id,
        Document.deleted_at.is_(None),
    )
    return list((await session.scalars(apply_keyset(stmt, Document, cursor, limit))).all())


async def count_active(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> int:
    """Documents that count towards the per-prospect limit (rejected/failed/deleted do not)."""
    return int(
        await session.scalar(
            select(func.count())
            .select_from(Document)
            .where(
                Document.workspace_id == workspace_id,
                Document.prospect_id == prospect_id,
                Document.deleted_at.is_(None),
                Document.status.not_in(_NOT_COUNTED),
            )
        )
        or 0
    )


async def has_duplicate(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    sha256: str,
    exclude: uuid.UUID,
) -> bool:
    found = await session.scalar(
        select(Document.id)
        .where(
            Document.workspace_id == workspace_id,
            Document.prospect_id == prospect_id,
            Document.sha256 == sha256,
            Document.id != exclude,
            Document.deleted_at.is_(None),
            Document.status.not_in(_NOT_COUNTED),
        )
        .limit(1)
    )
    return found is not None


async def list_crawl_pages(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    *,
    job_id: uuid.UUID | None,
    cursor: str | None,
    limit: int,
) -> list[CrawlPage]:
    stmt: Select[CrawlPage] = select(CrawlPage).where(
        CrawlPage.workspace_id == workspace_id, CrawlPage.prospect_id == prospect_id
    )
    if job_id is not None:
        stmt = stmt.where(CrawlPage.job_id == job_id)
    return list((await session.scalars(apply_keyset(stmt, CrawlPage, cursor, limit))).all())


async def previous_page(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    final_url: str,
    exclude_job: uuid.UUID,
) -> CrawlPage | None:
    """Latest indexed page of an earlier crawl at the same URL (cache and supersede check)."""
    return await session.scalar(
        select(CrawlPage)
        .where(
            CrawlPage.workspace_id == workspace_id,
            CrawlPage.prospect_id == prospect_id,
            CrawlPage.final_url == final_url,
            CrawlPage.job_id != exclude_job,
            CrawlPage.status.in_((CrawlPageStatus.FETCHED, CrawlPageStatus.UNCHANGED)),
        )
        .order_by(CrawlPage.fetched_at.desc())
        .limit(1)
    )
