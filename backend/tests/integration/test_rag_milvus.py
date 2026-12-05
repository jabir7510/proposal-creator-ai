"""Real Milvus + PostgreSQL: isolation filters, catalogue status, indexing idempotency, purge,
embedding cache. Uses a per-run collection (tests.t2_support.TEST_COLLECTION)."""

import uuid
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import Role
from app.core.principal import Principal
from app.domain.contracts import (
    INDEX_SOURCE_TASK,
    PURGE_SOURCE_TASK,
    KnowledgeDomain,
    PurgeSourceRequest,
)
from app.models.jobs import Job, JobStatus
from app.models.knowledge import Capability, CapabilityStatus, KnowledgeChunk
from app.providers.ai import get_ai_provider
from app.providers.ai.base import EmbedKind
from app.providers.storage import Keys, get_storage
from app.rag.embeddings import EmbeddingService
from app.rag.evaluation import build_document, load_corpus
from app.rag.retrieval import Retriever
from app.rag.vector_store import (
    CatalogScope,
    ProspectScope,
    ScopeError,
    SourceScope,
    VectorRepository,
    search_scope,
)
from app.schemas.knowledge import CapabilityReview, CapabilityUpdate
from app.services import capabilities as capability_service
from app.services import jobs as job_service
from app.services.knowledge_index import purge_source
from app.workers import tasks_rag
from app.workers.base import run_job
from tests.integration.conftest import MakeMember, MakeWorkspace
from tests.t2_support import (
    add_capability,
    add_corpus_capabilities,
    index_sample,
    make_prospect,
    reindex_capability,
    sessionmaker,
    vectors,
)

__all__ = ["vectors"]
pytestmark = pytest.mark.usefixtures("vectors")


def retriever() -> Retriever:
    return Retriever(sessionmaker(), EmbeddingService(sessionmaker()))


async def test_prospect_search_never_crosses_workspace_or_prospect(
    session: AsyncSession, make_workspace: MakeWorkspace
) -> None:
    ws_a, ws_b = await make_workspace(), await make_workspace()
    p1 = await make_prospect(session, ws_a)
    p2 = await make_prospect(session, ws_a)
    p3 = await make_prospect(session, ws_b)
    await index_sample(ws_a, p1.id, "gulf-mutual")
    await index_sample(ws_a, p2.id, "northwind")
    await index_sample(ws_b, p3.id, "gulf-mutual")  # identical text in another workspace

    queries = ["claims triage IFRS 17", "SAP ERP integration REST API commission"]
    hits = await retriever().search(ProspectScope(ws_a, p1.id), queries, top_k=20)
    assert hits, "expected results for the authorised prospect"
    ids = {h.chunk_id for h in hits}
    async with sessionmaker()() as s:
        owners = set(
            (
                await s.execute(
                    select(KnowledgeChunk.workspace_id, KnowledgeChunk.prospect_id).where(
                        KnowledgeChunk.id.in_(ids)
                    )
                )
            ).all()
        )
    assert owners == {(ws_a, p1.id)}
    other = await retriever().search(ProspectScope(ws_a, p2.id), ["claims triage"], top_k=20)
    assert all("claims triage" not in h.text for h in other)
    # A workspace with no content for that prospect id sees nothing at all.
    assert await retriever().search(ProspectScope(ws_b, p1.id), queries) == []


async def test_catalogue_search_returns_only_approved(
    session: AsyncSession, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    ws = await make_workspace()
    await add_corpus_capabilities(session, ws)
    hits = await retriever().search(
        CatalogScope(ws), ["claims fraud scoring", "mainframe claims screens", "claims triage"]
    )
    keys = {h.capability_key for h in hits}
    assert "eval-claims-workflow" in keys
    assert not keys & {"eval-fraud-ai", "eval-legacy-mainframe"}

    # Approving the draft makes it searchable; editing sends it back to draft and hides it.
    admin = await make_member(ws, Role.SUPER_ADMIN)
    principal = Principal(admin.user_id, ws, Role.SUPER_ADMIN, admin.email, "A")
    async with sessionmaker()() as s:
        fraud = await s.scalar(
            select(Capability).where(
                Capability.workspace_id == ws,
                Capability.key == "eval-fraud-ai",
            )
        )
        assert fraud is not None
        fraud = await capability_service.review(
            s, principal, fraud.id, fraud.version, CapabilityReview(decision="approve")
        )
    await reindex_capability(fraud)
    keys = {h.capability_key for h in await retriever().search(CatalogScope(ws), ["fraud"])}
    assert "eval-fraud-ai" in keys
    async with sessionmaker()() as s:
        fraud = await capability_service.update(
            s, principal, fraud.id, fraud.version, CapabilityUpdate(summary="Fraud scoring v2.")
        )
    assert fraud.status == CapabilityStatus.DRAFT and fraud.revision == 2
    # Before the re-index job runs, stale vectors are already filtered out in PostgreSQL.
    keys = {h.capability_key for h in await retriever().search(CatalogScope(ws), ["fraud"])}
    assert "eval-fraud-ai" not in keys
    await reindex_capability(fraud)
    keys = {h.capability_key for h in await retriever().search(CatalogScope(ws), ["fraud"])}
    assert "eval-fraud-ai" not in keys

    # Another workspace's catalogue is invisible.
    other = await make_workspace()
    assert await retriever().search(CatalogScope(other), ["claims triage"]) == []


async def test_prospect_search_without_prospect_id_raises(vectors: VectorRepository) -> None:
    ws = uuid.uuid4()
    with pytest.raises(ScopeError):
        search_scope(KnowledgeDomain.PROSPECT, ws, None)
    with pytest.raises(ScopeError):
        await vectors.hybrid_search("workspace_id != ''", "q", [0.0], 5, 5)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        await retriever().search(object(), ["q"])  # type: ignore[arg-type]


async def _index_job(
    session: AsyncSession,
    ws: uuid.UUID,
    prospect_id: uuid.UUID,
    doc_spec: dict[str, Any],
    revision: int,
) -> tuple[Job, dict[str, Any]]:
    doc = build_document(ws, prospect_id, doc_spec, revision=revision)
    key = Keys.extracted(ws, prospect_id, doc.source_id, revision)
    storage = get_storage()
    await storage.put_bytes(
        storage.uploads, key, doc.model_dump_json().encode(), "application/json"
    )
    kwargs = {
        "workspace_id": str(ws),
        "prospect_id": str(prospect_id),
        "domain": "prospect",
        "source_type": doc.source_type.value,
        "source_id": str(doc.source_id),
        "source_revision": revision,
        "extracted_object_key": key,
    }
    job = job_service.create_job(
        session,
        workspace_id=ws,
        job_type="ingestion.index",
        task_name=INDEX_SOURCE_TASK,
        queue="ingestion",
        prospect_id=prospect_id,
        payload=kwargs,
    )
    await session.commit()
    return job, kwargs


async def test_reindex_is_idempotent_and_replaces_older_revision(
    session: AsyncSession, make_workspace: MakeWorkspace, vectors: VectorRepository
) -> None:
    ws = await make_workspace()
    prospect = await make_prospect(session, ws)
    spec = next(p for p in load_corpus()["prospects"] if p["key"] == "gulf-mutual")
    rfp = spec["documents"][0]
    handler = tasks_rag.index_source.handler

    job, kwargs = await _index_job(session, ws, prospect.id, rfp, revision=1)
    await run_job(job.id, handler, kwargs)
    job2, _ = await _index_job(session, ws, prospect.id, rfp, revision=1)  # duplicate delivery
    await run_job(job2.id, handler, kwargs)
    await session.reset()
    jobs = list((await session.scalars(select(Job).where(Job.id.in_([job.id, job2.id])))).all())
    assert {j.status for j in jobs} == {JobStatus.SUCCEEDED}
    assert jobs[0].result["chunks"] == jobs[1].result["chunks"]
    assert int(str(jobs[0].result["chunks"])) > 0
    source_id = uuid.UUID(kwargs["source_id"])
    scope = SourceScope(ws, source_id, prospect.id)
    first = await vectors.count_source(scope)
    assert first == jobs[0].result["chunks"]

    # Revision 2 with less content replaces revision 1 everywhere.
    smaller = {**rfp, "blocks": rfp["blocks"][:2]}  # heading + one paragraph
    job3, kwargs3 = await _index_job(session, ws, prospect.id, smaller, revision=2)
    await run_job(job3.id, handler, kwargs3)
    assert await vectors.count_source(scope) == 1
    revisions = (
        await session.scalars(
            select(KnowledgeChunk.source_revision).where(KnowledgeChunk.source_id == source_id)
        )
    ).all()
    assert set(revisions) == {2}

    # A late duplicate of revision 1 never overwrites revision 2.
    job4, _ = await _index_job(session, ws, prospect.id, rfp, revision=1)
    await run_job(job4.id, handler, kwargs)
    await session.reset()
    late = await session.get_one(Job, job4.id)
    assert late.status == JobStatus.SUCCEEDED and late.result["skipped"] is True
    assert await vectors.count_source(scope) == 1


async def test_index_rejects_mismatched_or_ocr_documents(
    session: AsyncSession, make_workspace: MakeWorkspace
) -> None:
    ws = await make_workspace()
    prospect = await make_prospect(session, ws)
    spec = next(p for p in load_corpus()["prospects"] if p["key"] == "northwind")
    job, kwargs = await _index_job(session, ws, prospect.id, spec["documents"][0], revision=1)
    other = await make_prospect(session, ws)
    await run_job(job.id, tasks_rag.index_source.handler, {**kwargs, "prospect_id": str(other.id)})
    await session.reset()
    failed = await session.get_one(Job, job.id)
    assert failed.status == JobStatus.FAILED and failed.safe_error_code == "extracted_mismatch"


async def test_purge_deletes_only_the_exact_source(
    session: AsyncSession, make_workspace: MakeWorkspace, vectors: VectorRepository
) -> None:
    ws = await make_workspace()
    prospect = await make_prospect(session, ws)
    rfp_id, volumes_id = await index_sample(ws, prospect.id, "gulf-mutual")
    job = job_service.create_job(
        session,
        workspace_id=ws,
        job_type="ingestion.purge",
        task_name=PURGE_SOURCE_TASK,
        queue="ingestion",
        prospect_id=prospect.id,
    )
    await session.commit()
    kwargs = {"workspace_id": str(ws), "prospect_id": str(prospect.id), "source_id": str(rfp_id)}
    await run_job(job.id, tasks_rag.purge_source.handler, kwargs)
    assert await vectors.count_source(SourceScope(ws, rfp_id, prospect.id)) == 0
    assert await vectors.count_source(SourceScope(ws, volumes_id, prospect.id)) > 0
    remaining = await session.scalar(
        select(func.count())
        .select_from(KnowledgeChunk)
        .where(KnowledgeChunk.prospect_id == prospect.id)
    )
    assert remaining and remaining > 0
    # Purging again is harmless.
    again = await purge_source(
        sessionmaker(),
        PurgeSourceRequest(
            job_id=uuid.uuid4(), workspace_id=ws, prospect_id=prospect.id, source_id=rfp_id
        ),
    )
    assert again == {"chunks": 0, "vectors": 0}


class CountingProvider:
    def __init__(self) -> None:
        self.inner = get_ai_provider()
        self.name = self.inner.name
        self.embedding_dimensions = self.inner.embedding_dimensions
        self.embedding_model = self.inner.embedding_model
        self.model_name = self.inner.model_name
        self.max_input_tokens = self.inner.max_input_tokens
        self.calls = 0
        self.texts = 0

    async def embed(self, texts: list[str], kind: EmbedKind, titles: Any = None) -> Any:
        self.calls += 1
        self.texts += len(texts)
        return await self.inner.embed(texts, kind, titles)

    async def generate(self, request: Any, schema: Any) -> Any:
        return await self.inner.generate(request, schema)


async def test_embedding_cache_hits_and_batching() -> None:
    provider = CountingProvider()
    service = EmbeddingService(sessionmaker(), provider, batch_size=2)
    texts = [f"cache test {uuid.uuid4()}" for _ in range(5)]
    first = await service.embed([*texts, texts[0]], EmbedKind.DOCUMENT)
    assert provider.calls == 3 and provider.texts == 5  # deduplicated, batches of 2
    second = await service.embed(texts, EmbedKind.DOCUMENT)
    assert provider.calls == 3  # all cache hits
    assert second == first[:5] and first[5] == first[0]
    assert service.cache_hits >= 5
    # The query kind is cached separately (providers embed queries differently).
    await service.embed(texts[:1], EmbedKind.QUERY)
    assert provider.calls == 4


async def test_bm25_finds_exact_codes(session: AsyncSession, make_workspace: MakeWorkspace) -> None:
    ws = await make_workspace()
    await add_capability(session, ws, "code-zx", "Handles regulation code ZX4471 filings.")
    await add_capability(session, ws, "other", "General ledger posting and reconciliation.")
    hits = await retriever().search(CatalogScope(ws), ["ZX4471"], top_k=1)
    assert hits and hits[0].capability_key == "code-zx"
