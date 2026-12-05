"""Queues indexing jobs for every current knowledge source of every workspace.

Needed after the embedding model changes (a new, empty vector collection). Safe to run again:
indexing is idempotent and a source that already has an unfinished job is skipped. Nothing is
deleted here.
"""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.contracts import INDEX_SOURCE_TASK, SourceType
from app.ingestion.formats import FORMATS
from app.models.crawl import CrawlPage, CrawlPageStatus
from app.models.documents import Document, DocumentStatus
from app.models.identity import Workspace
from app.models.jobs import TERMINAL_JOB_STATUSES, Job
from app.models.knowledge import Capability, CapabilityStatus
from app.services import audit, jobs
from app.services.capabilities import enqueue_index
from app.services.document_pipeline import index_payload

BATCH = 500


async def _busy(session: AsyncSession, workspace_id: uuid.UUID) -> set[uuid.UUID]:
    """Sources with an indexing job that has not finished."""
    rows = await session.scalars(
        select(Job.entity_id).where(
            Job.workspace_id == workspace_id,
            Job.job_type.in_(("source_index", "catalog.index")),
            Job.status.not_in(TERMINAL_JOB_STATUSES),
        )
    )
    return {r for r in rows if r is not None}


def _enqueue_source(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    source_type: str,
    source_id: uuid.UUID,
    revision: int,
    key: str,
) -> None:
    jobs.create_job(
        session,
        workspace_id=workspace_id,
        prospect_id=prospect_id,
        entity_id=source_id,
        job_type="source_index",
        task_name=INDEX_SOURCE_TASK,
        queue="ingestion",
        payload=index_payload(workspace_id, prospect_id, source_type, source_id, revision, key),
    )


async def _reindex_workspace(session: AsyncSession, workspace_id: uuid.UUID) -> dict[str, int]:
    busy = await _busy(session, workspace_id)
    counts = {"documents": 0, "pages": 0, "capabilities": 0, "skipped": 0}

    documents = (
        await session.execute(
            select(
                Document.id,
                Document.prospect_id,
                Document.extension,
                Document.revision,
                Document.extracted_object_key,
            ).where(
                Document.workspace_id == workspace_id,
                Document.deleted_at.is_(None),
                Document.status == DocumentStatus.EXTRACTED,
                Document.extracted_object_key.is_not(None),
                Document.block_count > 0,
            )
        )
    ).all()
    for source_id, prospect_id, extension, revision, key in documents:
        assert key is not None  # noqa: S101 - filtered in the query
        if source_id in busy:
            counts["skipped"] += 1
            continue
        source_type = FORMATS[extension][1].value
        _enqueue_source(session, workspace_id, prospect_id, source_type, source_id, revision, key)
        counts["documents"] += 1

    # The current version of a page is its newest fetched row per final URL.
    newest = (
        select(
            CrawlPage.id,
            CrawlPage.prospect_id,
            CrawlPage.extracted_object_key,
            func.row_number()
            .over(
                partition_by=(CrawlPage.prospect_id, CrawlPage.final_url),
                order_by=(CrawlPage.fetched_at.desc(), CrawlPage.id.desc()),
            )
            .label("age"),
        )
        .where(
            CrawlPage.workspace_id == workspace_id,
            CrawlPage.status == CrawlPageStatus.FETCHED,
            CrawlPage.extracted_object_key.is_not(None),
        )
        .subquery()
    )
    pages = (
        await session.execute(
            select(newest.c.id, newest.c.prospect_id, newest.c.extracted_object_key).where(
                newest.c.age == 1
            )
        )
    ).all()
    for source_id, prospect_id, key in pages:
        assert key is not None  # noqa: S101 - filtered in the query
        if source_id in busy:
            counts["skipped"] += 1
            continue
        _enqueue_source(
            session, workspace_id, prospect_id, SourceType.WEBSITE.value, source_id, 1, key
        )
        counts["pages"] += 1

    capabilities = (
        await session.scalars(
            select(Capability).where(
                Capability.workspace_id == workspace_id,
                Capability.status == CapabilityStatus.APPROVED,
            )
        )
    ).all()
    for capability in capabilities:
        if capability.id in busy:
            counts["skipped"] += 1
            continue
        enqueue_index(session, capability, None)
        counts["capabilities"] += 1

    queued = counts["documents"] + counts["pages"] + counts["capabilities"]
    if queued:
        audit.record(
            session,
            workspace_id=workspace_id,
            actor_type="system",
            action="knowledge_reindex.requested",
            entity_type="workspace",
            entity_id=workspace_id,
            details=dict(counts),
        )
    return counts


async def reindex_all(sm: async_sessionmaker[AsyncSession]) -> dict[str, Any]:
    """One transaction per workspace; returns the counts per workspace slug."""
    async with sm() as session:
        workspaces = (await session.execute(select(Workspace.id, Workspace.slug))).all()
    result: dict[str, Any] = {}
    for workspace_id, slug in workspaces:
        async with sm() as session:
            # Two concurrent runs queue one after the other, so the second sees the first's jobs.
            await session.execute(
                select(func.pg_advisory_xact_lock(func.hashtextextended(str(workspace_id), 1)))
            )
            result[slug] = await _reindex_workspace(session, workspace_id)
            await session.commit()
    return result
