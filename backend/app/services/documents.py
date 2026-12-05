"""Upload flow (request handlers): presign -> client PUT to storage -> complete -> worker job.

The API never receives file bytes and never parses files. Object keys are generated here; the
client only names the file for display.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.principal import Principal
from app.domain.contracts import PURGE_SOURCE_TASK
from app.ingestion.formats import FORMATS, extension_of
from app.models.documents import Document, DocumentStatus
from app.models.prospects import ProspectStatus
from app.providers.storage import DOWNLOAD_URL_SECONDS, UPLOAD_URL_SECONDS, Keys, ObjectStorage
from app.repositories import documents as repo
from app.schemas.documents import (
    CompleteUploadRequest,
    DownloadUrl,
    PresignRequest,
    PresignResponse,
)
from app.schemas.jobs import JobAccepted
from app.services import audit, jobs
from app.services import prospects as prospect_service
from app.services.document_state import transition
from app.services.idempotency import run_idempotent

PROCESS_DOCUMENT_TASK = "ingestion.process_document"
DELETE_DOCUMENT_FILES_TASK = "ingestion.delete_document_files"
UNREADABLE = frozenset({DocumentStatus.PENDING_UPLOAD, DocumentStatus.REJECTED})


async def get_or_404(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    document_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Document:
    document = await repo.get_document(
        session, principal.workspace_id, document_id, prospect_id=prospect_id, for_update=for_update
    )
    if document is None:  # same answer for missing, deleted, other prospect, other workspace
        raise NotFoundError("Document not found")
    return document


async def request_upload(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    body: PresignRequest,
    settings: Settings,
    storage: ObjectStorage,
) -> PresignResponse:
    extension = extension_of(body.filename)
    if extension is None:
        raise AppError(
            "This file type is not supported. Upload PDF, DOCX, XLSX, PPTX, CSV or TXT.",
            code="unsupported_type",
        )
    if body.size_bytes > settings.upload_max_bytes:
        raise AppError(
            f"The file is larger than the {settings.upload_max_bytes // (1024 * 1024)} MB limit.",
            code="file_too_large",
        )
    # Row lock serialises concurrent presigns, so the per-prospect limit cannot be overshot.
    prospect = await prospect_service.get_or_404(session, principal, prospect_id, for_update=True)
    if prospect.status == ProspectStatus.ARCHIVED:
        raise ConflictError("Archived leads cannot receive uploads", code="prospect_archived")
    if await repo.count_active(session, principal.workspace_id, prospect_id) >= (
        settings.upload_max_files_per_prospect
    ):
        raise ConflictError(
            "This lead has reached its document limit. Delete a document first.",
            code="document_limit_reached",
        )
    content_type = FORMATS[extension][0]
    document = Document(
        id=uuid.uuid4(),
        workspace_id=principal.workspace_id,
        prospect_id=prospect_id,
        original_filename=body.filename,
        extension=extension,
        content_type=content_type,
        declared_size=body.size_bytes,
        status=DocumentStatus.PENDING_UPLOAD,
        revision=1,
        warning_count=0,
        uploaded_by=principal.user_id,
    )
    document.object_key = Keys.upload(
        principal.workspace_id, prospect_id, document.id, f"original.{extension}"
    )
    session.add(document)
    audit.record(
        session,
        principal=principal,
        action="document.upload_requested",
        entity_type="document",
        entity_id=document.id,
        prospect_id=prospect_id,
        details={"extension": extension, "size_bytes": body.size_bytes},
    )
    await session.commit()
    # Signed after commit: no transaction is held across the storage call.
    url = await storage.presign_put(storage.uploads, document.object_key, content_type)
    return PresignResponse(
        document_id=document.id,
        upload_url=url,
        headers={"Content-Type": content_type},
        expires_at=datetime.now(UTC) + timedelta(seconds=UPLOAD_URL_SECONDS),
    )


async def complete_upload(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    body: CompleteUploadRequest,
    idempotency_key: str | None,
    storage: ObjectStorage,
) -> JobAccepted:
    async def action() -> JobAccepted:
        document = await get_or_404(session, principal, prospect_id, body.document_id)
        _require_pending(document)
        info = await storage.head(storage.uploads, document.object_key)  # no lock held
        if info is None:
            raise ConflictError("The file has not been uploaded yet", code="upload_not_found")
        if info.size != document.declared_size:
            raise ConflictError(
                "The uploaded file size does not match the declared size",
                code="upload_size_mismatch",
            )
        document = await get_or_404(
            session, principal, prospect_id, body.document_id, for_update=True
        )
        _require_pending(document)  # a concurrent completion may have won
        transition(document, DocumentStatus.UPLOADED)
        document.byte_size = info.size
        job = jobs.create_job(
            session,
            workspace_id=principal.workspace_id,
            prospect_id=prospect_id,
            entity_id=document.id,
            job_type="document_ingest",
            task_name=PROCESS_DOCUMENT_TASK,
            queue="ingestion",
            created_by=principal.user_id,
            payload={"document_id": str(document.id)},
        )
        document.last_job_id = job.id
        audit.record(
            session,
            principal=principal,
            action="document.uploaded",
            entity_type="document",
            entity_id=document.id,
            prospect_id=prospect_id,
            details={"size_bytes": info.size, "job_id": str(job.id)},
        )
        return JobAccepted(job_id=job.id, status=job.status)

    return await run_idempotent(
        session,
        principal,
        scope=f"document:complete:{prospect_id}",
        key=idempotency_key,
        body=body,
        response_model=JobAccepted,
        action=action,
    )


def _require_pending(document: Document) -> None:
    if document.status != DocumentStatus.PENDING_UPLOAD:
        raise ConflictError("This upload was already completed", code="upload_already_completed")


async def download_url(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    document_id: uuid.UUID,
    storage: ObjectStorage,
) -> DownloadUrl:
    document = await get_or_404(session, principal, prospect_id, document_id)
    if document.status in UNREADABLE:
        # Rejected files may be malicious; pending ones have no verified object yet.
        raise ConflictError("This document cannot be downloaded", code="document_not_downloadable")
    audit.record(
        session,
        principal=principal,
        action="document.downloaded",
        entity_type="document",
        entity_id=document.id,
        prospect_id=prospect_id,
    )
    await session.commit()
    url = await storage.presign_get(
        storage.uploads, document.object_key, download_name=document.original_filename
    )
    return DownloadUrl(
        url=url, expires_at=datetime.now(UTC) + timedelta(seconds=DOWNLOAD_URL_SECONDS)
    )


async def delete_document(
    session: AsyncSession, principal: Principal, prospect_id: uuid.UUID, document_id: uuid.UUID
) -> JobAccepted:
    """Soft delete. Jobs then purge the indexed chunks/vectors and delete the stored objects;
    the audit row commits with the flag."""
    document = await get_or_404(session, principal, prospect_id, document_id, for_update=True)
    document.deleted_at = datetime.now(UTC)
    purge = jobs.create_job(
        session,
        workspace_id=principal.workspace_id,
        prospect_id=prospect_id,
        entity_id=document.id,
        job_type="source_purge",
        task_name=PURGE_SOURCE_TASK,
        queue="ingestion",
        created_by=principal.user_id,
        payload={
            "workspace_id": str(principal.workspace_id),
            "prospect_id": str(prospect_id),
            "source_id": str(document.id),
        },
    )
    jobs.create_job(
        session,
        workspace_id=principal.workspace_id,
        prospect_id=prospect_id,
        entity_id=document.id,
        job_type="document_files_delete",
        task_name=DELETE_DOCUMENT_FILES_TASK,
        queue="ingestion",
        created_by=principal.user_id,
        payload={"document_id": str(document.id)},
    )
    audit.record(
        session,
        principal=principal,
        action="document.deleted",
        entity_type="document",
        entity_id=document.id,
        prospect_id=prospect_id,
        details={"purge_job_id": str(purge.id)},
    )
    await session.commit()
    return JobAccepted(job_id=purge.id, status=purge.status)
