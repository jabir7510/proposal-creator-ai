"""Indexing and purging of knowledge sources (PostgreSQL chunks + Milvus vectors).

Idempotent: chunk IDs are deterministic per (source, revision, index), PostgreSQL rows for the
source are replaced in one transaction, then vectors are upserted and every other vector of
the source is deleted by exact filter. A newer revision already indexed is never overwritten.
"""

import uuid
from dataclasses import dataclass
from typing import Any

import structlog
from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.domain.contracts import (
    ExtractedDocument,
    ExtractionStatus,
    IndexSourceRequest,
    KnowledgeDomain,
    PurgeSourceRequest,
)
from app.models.knowledge import Capability, KnowledgeChunk
from app.providers.ai.base import EmbedKind
from app.providers.storage import get_storage
from app.rag.chunker import chunk_document, chunk_id
from app.rag.embeddings import EmbeddingService
from app.rag.vector_store import SourceScope, VectorRepository, VectorRow, get_vector_repository
from app.services import audit

log = structlog.get_logger("indexing")
MAX_EXTRACTED_BYTES = 64 * 1024 * 1024
NOT_CATALOG = "n/a"


class IndexingError(Exception):
    """Permanent: the input cannot be indexed (never retried)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


@dataclass
class IndexOutcome:
    chunks: int
    skipped: bool = False
    deleted_vectors: int = 0
    cache_hits: int = 0

    def summary(self) -> dict[str, Any]:
        return {
            "chunks": self.chunks,
            "skipped": self.skipped,
            "deleted_vectors": self.deleted_vectors,
            "embedding_cache_hits": self.cache_hits,
        }


async def load_extracted(request: IndexSourceRequest) -> ExtractedDocument:
    storage = get_storage()
    try:
        raw = await storage.get_bytes(
            storage.uploads, request.extracted_object_key, max_bytes=MAX_EXTRACTED_BYTES
        )
    except ValueError as exc:
        raise IndexingError("extracted_too_large", "Extracted content is too large") from exc
    try:
        return ExtractedDocument.model_validate_json(raw)
    except ValidationError as exc:
        raise IndexingError("extracted_invalid", "Extracted content is malformed") from exc


def _check_matches(request: IndexSourceRequest, doc: ExtractedDocument) -> None:
    pairs = [
        (request.workspace_id, doc.workspace_id),
        (request.prospect_id, doc.prospect_id),
        (request.domain, doc.domain),
        (request.source_id, doc.source_id),
        (request.source_revision, doc.source_revision),
    ]
    if any(a != b for a, b in pairs):
        raise IndexingError("extracted_mismatch", "Extracted content does not match the request")
    if (doc.domain == KnowledgeDomain.PROSPECT) != (doc.prospect_id is not None):
        raise IndexingError("invalid_scope", "Prospect content needs a prospect, catalogue none")
    if doc.status == ExtractionStatus.OCR_REQUIRED:
        raise IndexingError("ocr_required", "The document needs OCR before it can be indexed")


async def index_document(
    sm: async_sessionmaker[AsyncSession],
    request: IndexSourceRequest,
    doc: ExtractedDocument,
    *,
    embeddings: EmbeddingService | None = None,
    vectors: VectorRepository | None = None,
) -> IndexOutcome:
    _check_matches(request, doc)
    settings = get_settings()
    embeddings = embeddings or EmbeddingService(sm)
    vectors = vectors or get_vector_repository()
    ws, source_id, revision = request.workspace_id, request.source_id, request.source_revision

    async with sm() as session:
        newest = await session.scalar(
            select(func.max(KnowledgeChunk.source_revision)).where(
                KnowledgeChunk.workspace_id == ws, KnowledgeChunk.source_id == source_id
            )
        )
        catalog_status = NOT_CATALOG
        if request.domain == KnowledgeDomain.PROVIDER_CATALOG:
            capability = await session.scalar(
                select(Capability).where(Capability.workspace_id == ws, Capability.id == source_id)
            )
            if capability is None:
                raise IndexingError("capability_not_found", "Capability no longer exists")
            if capability.revision > revision:
                newest = max(newest or 0, capability.revision)
            catalog_status = capability.status.value
    if newest is not None and newest > revision:
        log.info("index_superseded", source_id=str(source_id), revision=revision, newest=newest)
        return IndexOutcome(chunks=0, skipped=True)

    drafts = chunk_document(doc, settings.rag_chunk_tokens, settings.rag_chunk_overlap_tokens)
    if not drafts:
        raise IndexingError("no_text", "The source has no indexable text")
    title = (doc.title or doc.filename or doc.url or "")[:300] or None
    dense = await embeddings.embed(
        [d.text for d in drafts], EmbedKind.DOCUMENT, [title] * len(drafts)
    )
    ids = [chunk_id(ws, source_id, revision, d.index) for d in drafts]

    async with sm() as session:
        # Serialises concurrent re-indexing of the same source.
        await session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(str(source_id), 0)))
        )
        await session.execute(
            delete(KnowledgeChunk).where(
                KnowledgeChunk.workspace_id == ws, KnowledgeChunk.source_id == source_id
            )
        )
        await session.execute(
            insert(KnowledgeChunk).values(
                [
                    {
                        "id": cid,
                        "workspace_id": ws,
                        "prospect_id": request.prospect_id,
                        "domain": request.domain,
                        "source_type": request.source_type,
                        "source_id": source_id,
                        "source_revision": revision,
                        "chunk_index": d.index,
                        "title": title,
                        "text": d.text,
                        "token_count": d.token_count,
                        "text_hash": d.text_hash,
                        "location": d.location,
                    }
                    for cid, d in zip(ids, drafts, strict=True)
                ]
            )
        )
        audit.record(
            session,
            workspace_id=ws,
            action="knowledge_source.indexed",
            entity_type="knowledge_source",
            entity_id=source_id,
            prospect_id=request.prospect_id,
            details={"revision": revision, "chunks": len(drafts), "domain": request.domain.value},
        )
        await session.commit()

    await vectors.upsert(
        [
            VectorRow(
                chunk_id=cid,
                workspace_id=ws,
                prospect_id=request.prospect_id,
                domain=request.domain,
                source_type=request.source_type,
                source_id=source_id,
                source_revision=revision,
                catalog_status=catalog_status,
                chunk_hash=d.text_hash,
                text=d.text,
                dense=v,
            )
            for cid, d, v in zip(ids, drafts, dense, strict=True)
        ]
    )
    deleted = await vectors.delete_source(
        SourceScope(ws, source_id, request.prospect_id), keep_ids=ids
    )
    return IndexOutcome(
        chunks=len(drafts), deleted_vectors=deleted, cache_hits=embeddings.cache_hits
    )


async def purge_source(
    sm: async_sessionmaker[AsyncSession],
    request: PurgeSourceRequest,
    *,
    vectors: VectorRepository | None = None,
) -> dict[str, Any]:
    vectors = vectors or get_vector_repository()
    scope = SourceScope(request.workspace_id, request.source_id, request.prospect_id)
    deleted_vectors = await vectors.delete_source(scope)
    async with sm() as session:
        stmt = delete(KnowledgeChunk).where(
            KnowledgeChunk.workspace_id == request.workspace_id,
            KnowledgeChunk.source_id == request.source_id,
        )
        stmt = stmt.where(
            KnowledgeChunk.prospect_id == request.prospect_id
            if request.prospect_id
            else KnowledgeChunk.prospect_id.is_(None)
        )
        result = await session.execute(stmt)
        audit.record(
            session,
            workspace_id=request.workspace_id,
            action="knowledge_source.purged",
            entity_type="knowledge_source",
            entity_id=request.source_id,
            prospect_id=request.prospect_id,
            details={"chunks": result.rowcount, "vectors": deleted_vectors},  # type: ignore[attr-defined]
        )
        await session.commit()
    return {"chunks": result.rowcount, "vectors": deleted_vectors}  # type: ignore[attr-defined]


def new_index_request(
    *, job_id: uuid.UUID, doc: ExtractedDocument, object_key: str
) -> IndexSourceRequest:
    return IndexSourceRequest(
        job_id=job_id,
        workspace_id=doc.workspace_id,
        prospect_id=doc.prospect_id,
        domain=doc.domain,
        source_type=doc.source_type,
        source_id=doc.source_id,
        source_revision=doc.source_revision,
        extracted_object_key=object_key,
    )
