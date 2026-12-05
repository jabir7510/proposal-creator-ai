"""Worker side of the upload flow: validate, scan, dedupe, extract, store, enqueue indexing.

Idempotent: re-reads the document first, skips deleted or finished ones, and a retried attempt
restarts from validation. File bytes and parser output never travel through Celery; the index
job receives IDs and the object key only.
"""

import asyncio
import hashlib
import uuid
from typing import Any

import structlog
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings, get_settings
from app.domain.contracts import INDEX_SOURCE_TASK, ExtractionStatus, KnowledgeDomain
from app.ingestion.errors import FileRejectedError, RejectReason, reject_message
from app.ingestion.formats import FORMATS
from app.ingestion.parsers import Caps, SourceMeta, parse_file
from app.ingestion.validation import Limits, validate
from app.models.documents import TERMINAL_DOCUMENT_STATUSES, Document, DocumentStatus
from app.models.jobs import Job
from app.providers.malware import MalwareScanner, ScannerUnavailableError, ScanVerdict, get_scanner
from app.providers.storage import Keys, ObjectStorage, get_storage
from app.repositories import documents as repo
from app.services import audit, jobs
from app.services.document_state import transition
from app.workers.base import JobContext, PermanentJobError, TransientJobError

log = structlog.get_logger("ingestion")


def limits_from(settings: Settings) -> Limits:
    return Limits(
        max_bytes=settings.upload_max_bytes,
        max_entries=settings.archive_max_entries,
        max_uncompressed=settings.archive_max_uncompressed_bytes,
        max_ratio=settings.archive_max_ratio,
        max_pdf_pages=settings.extract_max_pdf_pages,
    )


def caps_from(settings: Settings) -> Caps:
    return Caps(
        max_pdf_pages=settings.extract_max_pdf_pages,
        max_cells=settings.extract_max_cells,
        max_rows_per_table=settings.extract_max_rows_per_table,
    )


async def process_document(
    ctx: JobContext,
    document_id: str,
    *,
    storage: ObjectStorage | None = None,
    scanner: MalwareScanner | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    storage = storage or get_storage()
    scanner = scanner or get_scanner(settings)
    doc_id = uuid.UUID(document_id)

    async with ctx.sessionmaker() as session:
        document = await repo.get_document(session, ctx.workspace_id, doc_id, for_update=True)
        job = await session.get_one(Job, ctx.job_id)
        final_attempt = job.retry_count >= job.max_retries
        if document is None or document.status in TERMINAL_DOCUMENT_STATUSES:
            await session.commit()
            return {"skipped": "deleted_or_finished"}
        transition(document, DocumentStatus.VALIDATING)
        snapshot = (document.prospect_id, document.extension, document.object_key)
        filename, revision = document.original_filename, document.revision
        await session.commit()
    prospect_id, extension, object_key = snapshot

    try:
        await ctx.progress(10, "validating")
        data = await _read(storage, object_key, settings.upload_max_bytes)
        await asyncio.to_thread(validate, data, extension, limits_from(settings))
        await ctx.progress(25, "scanning")
        if await scanner.scan(data) == ScanVerdict.INFECTED:
            raise FileRejectedError(RejectReason.MALWARE_DETECTED)
        digest = hashlib.sha256(data).hexdigest()
        await _start_extraction(ctx, doc_id, prospect_id, digest)

        await ctx.progress(40, "extracting")
        meta = SourceMeta(ctx.workspace_id, prospect_id, doc_id, revision, filename=filename)
        extracted = await asyncio.to_thread(parse_file, extension, data, meta, caps_from(settings))
        del data
        key = Keys.extracted(ctx.workspace_id, prospect_id, doc_id, revision)
        await storage.put_bytes(
            storage.uploads,
            key,
            extracted.model_dump_json().encode(),
            "application/json",
            metadata={"parser-version": extracted.parser_version},
        )
        await ctx.progress(85, "saving")
        return await _finish(ctx, storage, doc_id, key, extracted.status, extracted)
    except FileRejectedError as exc:
        await _reject(ctx, doc_id, exc.reason)
        raise PermanentJobError(exc.reason.value, reject_message(exc.reason.value) or "") from exc
    except ScannerUnavailableError as exc:
        await _fail_if_final(ctx, doc_id, final_attempt)
        raise TransientJobError("scanner_unavailable", "Malware scanner unavailable") from exc
    except (BotoCoreError, ClientError) as exc:
        await _fail_if_final(ctx, doc_id, final_attempt)
        raise TransientJobError("storage_unavailable", "File storage unavailable") from exc
    except (PermanentJobError, TransientJobError):
        raise
    except Exception:
        await _fail_if_final(ctx, doc_id, final_attempt)
        raise


async def _read(storage: ObjectStorage, key: str, max_bytes: int) -> bytes:
    try:
        return await storage.get_bytes(storage.uploads, key, max_bytes=max_bytes)
    except ValueError as exc:  # larger than allowed
        raise FileRejectedError(RejectReason.FILE_TOO_LARGE) from exc
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
            raise FileRejectedError(RejectReason.EMPTY_FILE) from exc
        raise


async def _start_extraction(
    ctx: JobContext, doc_id: uuid.UUID, prospect_id: uuid.UUID, digest: str
) -> None:
    """Dedupe by checksum, then move to `extracting`. The partial unique index closes the race
    between two identical uploads."""
    async with ctx.sessionmaker() as session:
        if await repo.has_duplicate(session, ctx.workspace_id, prospect_id, digest, doc_id):
            raise FileRejectedError(RejectReason.DUPLICATE_FILE)
        document = await _locked(session, ctx, doc_id)
        document.sha256 = digest
        transition(document, DocumentStatus.EXTRACTING)
        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            raise FileRejectedError(RejectReason.DUPLICATE_FILE) from exc


async def _locked(session: Any, ctx: JobContext, doc_id: uuid.UUID) -> Document:
    document = await repo.get_document(session, ctx.workspace_id, doc_id, for_update=True)
    if document is None:  # deleted while we worked
        raise PermanentJobError("document_deleted", "The document was deleted")
    return document


async def _finish(
    ctx: JobContext,
    storage: ObjectStorage,
    doc_id: uuid.UUID,
    key: str,
    status: ExtractionStatus,
    extracted: Any,
) -> dict[str, Any]:
    async with ctx.sessionmaker() as session:
        document = await repo.get_document(session, ctx.workspace_id, doc_id, for_update=True)
        if document is None:
            await session.commit()
            await storage.delete(storage.uploads, key)  # deleted meanwhile: leave nothing behind
            return {"skipped": "deleted"}
        final = (
            DocumentStatus.OCR_REQUIRED
            if status == ExtractionStatus.OCR_REQUIRED
            else DocumentStatus.EXTRACTED
        )
        transition(document, final)
        document.extracted_object_key = key
        document.parser_version = extracted.parser_version
        document.extraction_status = status.value
        document.coverage = extracted.coverage
        document.block_count = len(extracted.blocks)
        document.warning_count = len(extracted.warnings)
        document.unit_count = _units(extracted)
        index_job_id = None
        if final == DocumentStatus.EXTRACTED and extracted.blocks:
            index_job = jobs.create_job(
                session,
                workspace_id=ctx.workspace_id,
                prospect_id=document.prospect_id,
                entity_id=document.id,
                job_type="source_index",
                task_name=INDEX_SOURCE_TASK,
                queue="ingestion",
                payload=index_payload(
                    ctx.workspace_id,
                    document.prospect_id,
                    FORMATS[document.extension][1].value,
                    document.id,
                    document.revision,
                    key,
                ),
            )
            index_job_id = str(index_job.id)
        audit.record(
            session,
            workspace_id=ctx.workspace_id,
            action="document.extracted",
            entity_type="document",
            entity_id=document.id,
            prospect_id=document.prospect_id,
            details={"status": final.value, "parser_version": extracted.parser_version},
        )
        await session.commit()
    return {
        "document_status": final.value,
        "blocks": len(extracted.blocks),
        "warnings": len(extracted.warnings),
        "index_job_id": index_job_id,
    }


def index_payload(
    workspace_id: uuid.UUID,
    prospect_id: uuid.UUID,
    source_type: str,
    source_id: uuid.UUID,
    revision: int,
    key: str,
) -> dict[str, Any]:
    """`IndexSourceRequest` fields without `job_id` (create_job adds it)."""
    return {
        "workspace_id": str(workspace_id),
        "prospect_id": str(prospect_id),
        "domain": KnowledgeDomain.PROSPECT.value,
        "source_type": source_type,
        "source_id": str(source_id),
        "source_revision": revision,
        "extracted_object_key": key,
    }


def _units(extracted: Any) -> int:
    seen: set[object] = set()
    for block in extracted.blocks:
        loc = block.location
        seen.add(loc.page or loc.slide or loc.sheet)
    seen.discard(None)
    return len(seen)


async def _reject(ctx: JobContext, doc_id: uuid.UUID, reason: RejectReason) -> None:
    async with ctx.sessionmaker() as session:
        document = await repo.get_document(session, ctx.workspace_id, doc_id, for_update=True)
        if document is None or document.status in TERMINAL_DOCUMENT_STATUSES:
            await session.commit()
            return
        transition(document, DocumentStatus.REJECTED)
        document.reject_reason = reason.value
        audit.record(
            session,
            workspace_id=ctx.workspace_id,
            action="document.rejected",
            entity_type="document",
            entity_id=document.id,
            prospect_id=document.prospect_id,
            details={"reason": reason.value},
        )
        await session.commit()
    log.info("document_rejected", document_id=str(doc_id), reason=reason.value)


async def _fail_if_final(ctx: JobContext, doc_id: uuid.UUID, final_attempt: bool) -> None:
    """On the last attempt the job will fail, so the document must not stay `validating`."""
    if not final_attempt:
        return
    async with ctx.sessionmaker() as session:
        document = await repo.get_document(session, ctx.workspace_id, doc_id, for_update=True)
        if document is not None and document.status not in TERMINAL_DOCUMENT_STATUSES:
            transition(document, DocumentStatus.FAILED)
        await session.commit()


async def delete_document_files(
    ctx: JobContext, document_id: str, *, storage: ObjectStorage | None = None
) -> dict[str, Any]:
    """Removes the original and every extracted revision of a soft-deleted document."""
    storage = storage or get_storage()
    async with ctx.sessionmaker() as session:
        document = await repo.get_document(
            session, ctx.workspace_id, uuid.UUID(document_id), include_deleted=True
        )
    if document is None or document.deleted_at is None:
        return {"skipped": "not_deleted"}
    try:
        await storage.delete(storage.uploads, document.object_key)
        removed = await storage.delete_prefix(
            storage.uploads,
            Keys.prospect_prefix(ctx.workspace_id, document.prospect_id)
            + f"extracted/{document.id}/",
        )
    except (BotoCoreError, ClientError) as exc:
        raise TransientJobError("storage_unavailable", "File storage unavailable") from exc
    return {"deleted_objects": removed + 1}
