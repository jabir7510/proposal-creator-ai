"""Knowledge indexing tasks (queue `ingestion`). Thin: they map errors and call services."""

import uuid
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Any

from pymilvus import MilvusException  # type: ignore[import-untyped]

from app.domain.contracts import (
    INDEX_SOURCE_TASK,
    PURGE_SOURCE_TASK,
    IndexSourceRequest,
    PurgeSourceRequest,
)
from app.providers.ai.base import AIProviderError
from app.services import capabilities, catalog_scrape, knowledge_index
from app.workers.base import JobContext, PermanentJobError, TransientJobError, job_task


@asynccontextmanager
async def _mapped_errors() -> AsyncIterator[None]:
    try:
        yield
    except knowledge_index.IndexingError as exc:
        raise PermanentJobError(exc.code, exc.safe_message) from exc
    except catalog_scrape.CatalogScrapeError as exc:
        raise PermanentJobError(exc.code, exc.safe_message) from exc
    except AIProviderError as exc:
        if exc.retryable:
            raise TransientJobError("ai_provider_unavailable") from exc
        raise PermanentJobError(
            "embedding_failed", "The embedding provider rejected the input"
        ) from exc
    except (MilvusException, ConnectionError, TimeoutError) as exc:
        raise TransientJobError("vector_store_unavailable") from exc


def _same_workspace(ctx: JobContext, workspace_id: uuid.UUID) -> None:
    if workspace_id != ctx.workspace_id:
        raise PermanentJobError("scope_mismatch", "The task does not belong to this workspace")


async def _run[T](awaitable: Awaitable[T]) -> T:
    async with _mapped_errors():
        return await awaitable


@job_task(INDEX_SOURCE_TASK, queue="ingestion")
async def index_source(ctx: JobContext, **kwargs: Any) -> dict[str, Any]:
    try:
        request = IndexSourceRequest(job_id=ctx.job_id, **kwargs)
    except ValueError as exc:
        raise PermanentJobError("invalid_request", "Invalid index request") from exc
    _same_workspace(ctx, request.workspace_id)
    await ctx.progress(10, "loading")
    doc = await _run(knowledge_index.load_extracted(request))
    await ctx.progress(30, "indexing")
    outcome = await _run(knowledge_index.index_document(ctx.sessionmaker, request, doc))
    return outcome.summary()


@job_task(PURGE_SOURCE_TASK, queue="ingestion")
async def purge_source(ctx: JobContext, **kwargs: Any) -> dict[str, Any]:
    try:
        request = PurgeSourceRequest(job_id=ctx.job_id, **kwargs)
    except ValueError as exc:
        raise PermanentJobError("invalid_request", "Invalid purge request") from exc
    _same_workspace(ctx, request.workspace_id)
    return await _run(knowledge_index.purge_source(ctx.sessionmaker, request))


@job_task(capabilities.INDEX_CAPABILITY_TASK, queue="ingestion")
async def index_capability(
    ctx: JobContext, capability_id: str, revision: int | None = None
) -> dict[str, Any]:
    outcome = await _run(
        capabilities.index_capability(
            ctx.sessionmaker, ctx.job_id, ctx.workspace_id, uuid.UUID(capability_id)
        )
    )
    return outcome.summary()


@job_task(capabilities.IMPORT_CATALOG_TASK, queue="ingestion")
async def import_catalog(ctx: JobContext) -> dict[str, Any]:
    await ctx.progress(10, "importing")
    return await _run(capabilities.run_import(ctx.sessionmaker, ctx.job_id, ctx.workspace_id))


@job_task(catalog_scrape.SCRAPE_CATALOG_TASK, queue="ingestion")
async def scrape_catalog(
    ctx: JobContext,
    base_url: str = "https://ainsurtek.com/",
    update_existing: bool = False,
) -> dict[str, Any]:
    await ctx.progress(15, "scraping")
    result = await _run(
        catalog_scrape.run_scrape(
            ctx.sessionmaker,
            ctx.job_id,
            ctx.workspace_id,
            base_url,
            update_existing=update_existing,
        )
    )
    await ctx.progress(95, "indexed")
    return result
