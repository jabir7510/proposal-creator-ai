"""Provider capability catalogue: CRUD, review transitions, indexing and the YAML import."""

import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError
from sqlalchemy import Select, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import ConflictError, NotFoundError, PreconditionFailedError
from app.core.principal import Principal
from app.domain.contracts import (
    Block,
    BlockKind,
    ExtractedDocument,
    ExtractionStatus,
    KnowledgeDomain,
    SourceType,
)
from app.models.jobs import Job
from app.models.knowledge import Capability, CapabilityStatus
from app.providers.storage import Keys, get_storage
from app.repositories.pagination import apply_keyset
from app.schemas.knowledge import CapabilityCreate, CapabilityReview, CapabilityUpdate
from app.services import audit, jobs
from app.services.knowledge_index import (
    IndexingError,
    IndexOutcome,
    index_document,
    new_index_request,
)

INDEX_CAPABILITY_TASK = "catalog.index_capability"
IMPORT_CATALOG_TASK = "catalog.import"
CATALOG_FILE = Path(__file__).resolve().parents[3] / "assets/catalog/ainsurtech_capabilities.yaml"
PARSER_VERSION = "catalog-v1"

ALLOWED: dict[CapabilityStatus, frozenset[CapabilityStatus]] = {
    CapabilityStatus.DRAFT: frozenset({CapabilityStatus.APPROVED, CapabilityStatus.REJECTED}),
    # Content edits send a reviewed record back to draft for re-review.
    CapabilityStatus.APPROVED: frozenset({CapabilityStatus.DRAFT}),
    CapabilityStatus.REJECTED: frozenset({CapabilityStatus.DRAFT}),
}


def transition(capability: Capability, new_status: CapabilityStatus) -> None:
    if new_status not in ALLOWED[capability.status]:
        raise ConflictError(
            f"Capability cannot move from {capability.status.value} to {new_status.value}",
            code="invalid_capability_transition",
        )
    capability.status = new_status


# ----------------------------------------------------------------------------- queries


def list_stmt(
    workspace_id: uuid.UUID, status: CapabilityStatus | None, cursor: str | None, limit: int
) -> Select[Capability]:
    stmt = select(Capability).where(Capability.workspace_id == workspace_id)
    if status:
        stmt = stmt.where(Capability.status == status)
    return apply_keyset(stmt, Capability, cursor, limit)


async def get_or_404(
    session: AsyncSession, principal: Principal, capability_id: uuid.UUID, for_update: bool = False
) -> Capability:
    stmt = select(Capability).where(
        Capability.workspace_id == principal.workspace_id, Capability.id == capability_id
    )
    if for_update:
        stmt = stmt.with_for_update()
    capability = await session.scalar(stmt)
    if capability is None:
        raise NotFoundError("Capability not found")
    return capability


# ----------------------------------------------------------------------------- writes


def _enqueue_index(session: AsyncSession, capability: Capability, actor: uuid.UUID | None) -> Job:
    return jobs.create_job(
        session,
        workspace_id=capability.workspace_id,
        job_type="catalog.index",
        task_name=INDEX_CAPABILITY_TASK,
        queue="ingestion",
        entity_id=capability.id,
        created_by=actor,
        payload={"capability_id": str(capability.id), "revision": capability.revision},
    )


async def create(session: AsyncSession, principal: Principal, data: CapabilityCreate) -> Capability:
    exists = await session.scalar(
        select(Capability.id).where(
            Capability.workspace_id == principal.workspace_id, Capability.key == data.key
        )
    )
    if exists:
        raise ConflictError("A capability with this key already exists", code="duplicate_key")
    capability = Capability(
        id=uuid.uuid4(),
        workspace_id=principal.workspace_id,
        created_by=principal.user_id,
        status=CapabilityStatus.DRAFT,
        revision=1,
        **data.model_dump(mode="json", exclude={"evidence_date"}),
        evidence_date=data.evidence_date,
    )
    session.add(capability)
    await session.flush()
    _enqueue_index(session, capability, principal.user_id)
    audit.record(
        session,
        principal=principal,
        action="capability.created",
        entity_type="capability",
        entity_id=capability.id,
    )
    await session.commit()
    await session.refresh(capability)  # server-side timestamps
    return capability


async def update(
    session: AsyncSession,
    principal: Principal,
    capability_id: uuid.UUID,
    expected_version: int,
    data: CapabilityUpdate,
) -> Capability:
    capability = await get_or_404(session, principal, capability_id, for_update=True)
    if capability.version != expected_version:
        raise PreconditionFailedError("This capability was changed by someone else. Reload.")
    changes = data.model_dump(mode="json", exclude_unset=True)
    if "evidence_date" in changes:
        changes["evidence_date"] = data.evidence_date
    changed = sorted(k for k, v in changes.items() if getattr(capability, k) != v)
    if not changed:
        return capability
    for key in changed:
        setattr(capability, key, changes[key])
    capability.revision += 1
    if capability.status != CapabilityStatus.DRAFT:
        transition(capability, CapabilityStatus.DRAFT)
        capability.reviewed_by = None
        capability.reviewed_at = None
    _enqueue_index(session, capability, principal.user_id)
    audit.record(
        session,
        principal=principal,
        action="capability.updated",
        entity_type="capability",
        entity_id=capability.id,
        details={"fields": changed, "revision": capability.revision},
    )
    await session.commit()
    await session.refresh(capability)  # server-side timestamps
    return capability


async def review(
    session: AsyncSession,
    principal: Principal,
    capability_id: uuid.UUID,
    expected_version: int,
    data: CapabilityReview,
) -> Capability:
    capability = await get_or_404(session, principal, capability_id, for_update=True)
    if capability.version != expected_version:
        raise PreconditionFailedError("This capability was changed by someone else. Reload.")
    target = CapabilityStatus.APPROVED if data.decision == "approve" else CapabilityStatus.REJECTED
    transition(capability, target)
    capability.reviewed_by = principal.user_id
    capability.reviewed_at = datetime.now(UTC)
    capability.review_note = data.note
    _enqueue_index(session, capability, principal.user_id)  # updates catalog_status in Milvus
    audit.record(
        session,
        principal=principal,
        action=f"capability.{target.value}",
        entity_type="capability",
        entity_id=capability.id,
        details={"revision": capability.revision},
    )
    await session.commit()
    await session.refresh(capability)  # server-side timestamps
    return capability


def create_import_job(session: AsyncSession, principal: Principal) -> Job:
    job = jobs.create_job(
        session,
        workspace_id=principal.workspace_id,
        job_type="catalog.import",
        task_name=IMPORT_CATALOG_TASK,
        queue="ingestion",
        created_by=principal.user_id,
        payload={},
    )
    audit.record(
        session,
        principal=principal,
        action="capability_import.requested",
        entity_type="job",
        entity_id=job.id,
    )
    return job


# ----------------------------------------------------------------------------- indexing


def capability_document(capability: Capability) -> ExtractedDocument:
    """Renders a reviewed record as an extracted document for chunking and retrieval."""
    loc = {"url": capability.source_urls[0] if capability.source_urls else None}
    blocks: list[Block] = [
        Block(kind=BlockKind.HEADING, text=capability.name),
        Block(
            kind=BlockKind.PARAGRAPH,
            text=f"{capability.name} ({capability.kind.value}, {capability.category}). "
            f"{capability.summary}",
            location=loc,
        ),
    ]
    sections = [
        ("Use cases", capability.use_cases),
        ("Industries", capability.industries),
        ("Prerequisites", capability.prerequisites),
        ("Integration needs", capability.integration_needs),
        ("Known exclusions", capability.exclusions),
    ]
    for title, items in sections:
        for item in items:
            blocks.append(Block(kind=BlockKind.LIST_ITEM, text=f"{title}: {item}", location=loc))
    return ExtractedDocument(
        workspace_id=capability.workspace_id,
        prospect_id=None,
        domain=KnowledgeDomain.PROVIDER_CATALOG,
        source_type=SourceType.MANUAL_CATALOG,
        source_id=capability.id,
        source_revision=capability.revision,
        title=capability.name,
        url=loc["url"],
        parser_version=PARSER_VERSION,
        status=ExtractionStatus.OK,
        coverage=1.0,
        blocks=tuple(blocks),
    )


async def index_capability(
    sm: async_sessionmaker[AsyncSession],
    job_id: uuid.UUID,
    workspace_id: uuid.UUID,
    capability_id: uuid.UUID,
) -> IndexOutcome:
    async with sm() as session:
        capability = await session.scalar(
            select(Capability).where(
                Capability.workspace_id == workspace_id, Capability.id == capability_id
            )
        )
    if capability is None:
        return IndexOutcome(chunks=0, skipped=True)
    doc = capability_document(capability)
    key = Keys.catalog(workspace_id, capability.id, capability.revision)
    storage = get_storage()
    await storage.put_bytes(
        storage.uploads, key, doc.model_dump_json().encode(), "application/json"
    )
    return await index_document(sm, new_index_request(job_id=job_id, doc=doc, object_key=key), doc)


def load_catalog_file(path: Path = CATALOG_FILE) -> list[CapabilityCreate]:
    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    entries = raw.get("capabilities", []) if isinstance(raw, dict) else []
    try:
        return [CapabilityCreate.model_validate(e) for e in entries]
    except ValidationError as exc:
        raise ValueError(f"catalog file is invalid: {exc.error_count()} errors") from exc


async def import_catalog(
    sm: async_sessionmaker[AsyncSession],
    job_id: uuid.UUID,
    workspace_id: uuid.UUID,
    actor: uuid.UUID | None,
    entries: list[CapabilityCreate],
) -> dict[str, int]:
    """Inserts new records as drafts (existing keys are never overwritten), then indexes them."""
    async with sm() as session:
        rows = [
            {
                "id": uuid.uuid4(),
                "workspace_id": workspace_id,
                "created_by": actor,
                "status": CapabilityStatus.DRAFT,
                "revision": 1,
                "version": 1,
                **e.model_dump(mode="json", exclude={"evidence_date"}),
                "evidence_date": e.evidence_date or date.today(),
            }
            for e in entries
        ]
        inserted = (
            list(
                (
                    await session.scalars(
                        insert(Capability)
                        .values(rows)
                        .on_conflict_do_nothing(index_elements=["workspace_id", "key"])
                        .returning(Capability.id)
                    )
                ).all()
            )
            if rows
            else []
        )
        audit.record(
            session,
            workspace_id=workspace_id,
            action="capability_import.completed",
            entity_type="job",
            entity_id=job_id,
            details={"inserted": len(inserted), "skipped": len(rows) - len(inserted)},
        )
        await session.commit()
    chunks = 0
    for capability_id in inserted:
        chunks += (await index_capability(sm, job_id, workspace_id, capability_id)).chunks
    return {"inserted": len(inserted), "skipped": len(rows) - len(inserted), "chunks": chunks}


async def run_import(
    sm: async_sessionmaker[AsyncSession], job_id: uuid.UUID, workspace_id: uuid.UUID
) -> dict[str, int]:
    try:
        entries = load_catalog_file()
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise IndexingError(
            "catalog_file_invalid", "The catalogue file is missing or invalid"
        ) from exc
    async with sm() as session:
        actor = await session.scalar(
            select(Job.created_by).where(Job.workspace_id == workspace_id, Job.id == job_id)
        )
    return await import_catalog(sm, job_id, workspace_id, actor, entries)
