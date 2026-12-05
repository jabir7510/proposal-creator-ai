"""Track T1 tasks: document validation/extraction, document file deletion and website crawl.
Tasks only delegate to services."""

from typing import Any

from app.services import crawl, document_pipeline
from app.services.documents import DELETE_DOCUMENT_FILES_TASK, PROCESS_DOCUMENT_TASK
from app.workers.base import JobContext, job_task


@job_task(PROCESS_DOCUMENT_TASK, queue="ingestion")
async def process_document(ctx: JobContext, document_id: str) -> dict[str, Any]:
    return await document_pipeline.process_document(ctx, document_id)


@job_task(DELETE_DOCUMENT_FILES_TASK, queue="ingestion")
async def delete_document_files(ctx: JobContext, document_id: str) -> dict[str, Any]:
    return await document_pipeline.delete_document_files(ctx, document_id)


@job_task(crawl.CRAWL_TASK, queue="crawl")
async def crawl_website(
    ctx: JobContext, start_url: str, max_pages: int, max_depth: int
) -> dict[str, Any]:
    return await crawl.run_crawl(ctx, start_url, max_pages, max_depth)
