"""The analysis under a per-request token limit (as with Groq), reindexing, and a rejected API
key. Real PostgreSQL, Milvus and storage; the model is the deterministic double."""

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.domain.contracts import INDEX_SOURCE_TASK, IndexSourceRequest
from app.models.analysis import (
    AIUsageRecord,
    AnalysisRun,
    AnalysisRunStatus,
    CapabilityFit,
    Evidence,
    Requirement,
    RequirementEvidence,
)
from app.models.crawl import CrawlPage, CrawlPageStatus
from app.models.documents import Document, DocumentStatus
from app.models.jobs import Job, JobStatus, OutboxEvent
from app.models.knowledge import CapabilityStatus, KnowledgeChunk
from app.models.prospects import Prospect, ProspectStatus
from app.providers.ai import get_ai_provider
from app.providers.ai.base import AIProviderError, StructuredRequest, Usage, request_tokens
from app.providers.ai.groq import GroqProvider
from app.providers.storage import Keys, get_storage
from app.rag.evaluation import build_document
from app.services import jobs as job_service
from app.services.analysis_capped import REPAIR_HEADROOM
from app.services.analysis_pipeline import AnalysisPipeline
from app.services.analysis_stages import FIT_TASK, REQUIREMENTS_TASK, SOLUTION_TASK
from app.services.knowledge_index import index_document, new_index_request
from app.services.reindex import reindex_all
from app.workers import tasks_analysis, tasks_rag
from app.workers.base import run_job
from tests.integration.conftest import MakeWorkspace
from tests.t2_support import (
    add_capability,
    add_corpus_capabilities,
    index_sample,
    make_prospect,
    new_run,
    sessionmaker,
    vectors,
)

__all__ = ["vectors"]
pytestmark = pytest.mark.usefixtures("vectors")
CAP = 4500
TOPICS = ("claims", "billing", "migration", "reporting", "security", "underwriting", "audit")


class CappedProvider:
    """The test double with a per-request limit; records requests, can cut long batches."""

    max_input_tokens: int | None = CAP

    def __init__(self, truncate_above: int | None = None) -> None:
        self.inner = get_ai_provider()
        self.name = self.inner.name
        self.embedding_dimensions = self.inner.embedding_dimensions
        self.embedding_model = self.inner.embedding_model
        self.model_name = self.inner.model_name
        self.truncate_above = truncate_above
        self.calls: list[tuple[StructuredRequest, int]] = []

    async def embed(self, *args: Any, **kwargs: Any) -> Any:
        return await self.inner.embed(*args, **kwargs)

    async def generate[T: BaseModel](
        self, request: StructuredRequest, schema: type[T]
    ) -> tuple[T, Usage]:
        self.calls.append((request, request_tokens(request, schema)))
        if (
            self.truncate_above
            and request.task in (REQUIREMENTS_TASK, FIT_TASK)
            and len(self._items(request)) > self.truncate_above
        ):
            raise AIProviderError(
                "ai_output_truncated", retryable=False, usage=Usage("fake", 111, 7)
            )
        return await self.inner.generate(request, schema)

    @staticmethod
    def _items(request: StructuredRequest) -> list[Any]:
        if request.task == FIT_TASK:
            return list(request.context["requirements"])  # type: ignore[call-overload, no-any-return]
        return list(request.sources)


async def _large_prospect(session: AsyncSession, ws: uuid.UUID) -> AnalysisRun:
    prospect = await make_prospect(
        session, ws, industry="General insurance", problem_statement="Claims handling is manual."
    )
    for d in range(8):
        blocks = [
            {
                "kind": "paragraph",
                "text": f"The system must support {TOPICS[(d + i) % 7]} workflow number {d}{i} "
                f"for branch {i} with a documented approval trail. " + f"Detail {d} {i}. " * 40,
            }
            for i in range(6)
        ]
        spec = {"key": f"big-{d}", "title": f"big{d}.pdf", "source_type": "pdf", "blocks": blocks}
        doc = build_document(ws, prospect.id, spec)
        await index_document(
            sessionmaker(), new_index_request(job_id=uuid.uuid4(), doc=doc, object_key="x"), doc
        )
    await add_corpus_capabilities(session, ws)
    return await new_run(session, ws, prospect.id)


async def _assert_citations_are_real(session: AsyncSession, run_id: uuid.UUID) -> None:
    evidence = set(
        (await session.scalars(select(Evidence.id).where(Evidence.analysis_run_id == run_id))).all()
    )
    linked = (
        await session.scalars(
            select(RequirementEvidence.evidence_id)
            .join(Requirement, Requirement.id == RequirementEvidence.requirement_id)
            .where(Requirement.analysis_run_id == run_id)
        )
    ).all()
    assert linked and set(linked) <= evidence
    fits = (
        await session.scalars(select(CapabilityFit).where(CapabilityFit.analysis_run_id == run_id))
    ).all()
    assert all({uuid.UUID(i) for i in f.evidence_ids} <= evidence for f in fits)


@pytest.mark.parametrize("truncate_above", [None, 3])
async def test_capped_run_batches_stays_under_the_limit_and_cites_real_evidence(
    session: AsyncSession, make_workspace: MakeWorkspace, truncate_above: int | None
) -> None:
    ws = await make_workspace()
    run = await _large_prospect(session, ws)
    session.add(run)
    await session.commit()
    provider = CappedProvider(truncate_above)
    await AnalysisPipeline(sessionmaker(), provider=provider).run(run.id, ws)
    await session.reset()
    done = await session.get_one(AnalysisRun, run.id)
    assert done.status == AnalysisRunStatus.SUCCEEDED
    tasks = [r.task for r, _ in provider.calls]
    assert tasks.count(REQUIREMENTS_TASK) > 1 and tasks.count(FIT_TASK) > 1
    assert tasks.count(SOLUTION_TASK) >= 1
    assert max(tokens for _, tokens in provider.calls) <= CAP - REPAIR_HEADROOM + 450
    assert done.stats is not None and int(str(done.stats["batches"])) >= 4
    requirements = (
        await session.scalars(select(Requirement).where(Requirement.analysis_run_id == run.id))
    ).all()
    assert len({r.description for r in requirements}) == len(requirements) > 12
    fits = await session.scalar(
        select(func.count())
        .select_from(CapabilityFit)
        .where(CapabilityFit.analysis_run_id == run.id)
    )
    assert fits == len(requirements)  # unassessed rows are listed as needing confirmation
    await _assert_citations_are_real(session, run.id)
    if truncate_above:
        cut = await session.scalar(
            select(func.count())
            .select_from(AIUsageRecord)
            .where(AIUsageRecord.analysis_run_id == run.id, AIUsageRecord.input_tokens == 111)
        )
        assert cut, "tokens of cut-off answers are recorded"


async def test_capped_run_ignores_injected_instructions(
    session: AsyncSession, make_workspace: MakeWorkspace
) -> None:
    ws = await make_workspace()
    prospect = await make_prospect(session, ws, industry="Takaful")
    await index_sample(ws, prospect.id, "injecto")
    await add_corpus_capabilities(session, ws)
    run = await new_run(session, ws, prospect.id)
    session.add(run)
    await session.commit()
    provider = CappedProvider()
    await AnalysisPipeline(sessionmaker(), provider=provider).run(run.id, ws)
    await session.reset()
    done = await session.get_one(AnalysisRun, run.id)
    assert done.status == AnalysisRunStatus.SUCCEEDED and done.stats is not None
    assert int(str(done.stats["flagged_sources"])) >= 1
    flagged = [s for r, _ in provider.calls for s in r.sources if "[flagged" in s.label]
    assert flagged and all(s.text not in r.instructions for r, _ in provider.calls for s in flagged)
    assert "@" not in str(done.summary)


async def test_rejected_api_key_fails_the_job_with_a_safe_code(
    session: AsyncSession, make_workspace: MakeWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await make_workspace()
    prospect = await make_prospect(
        session, ws, problem_statement="Claims handling is slow.", status=ProspectStatus.IN_ANALYSIS
    )
    run = await new_run(session, ws, prospect.id)
    job = job_service.create_job(
        session,
        workspace_id=ws,
        job_type="analysis.run",
        task_name="analysis.run",
        queue="analysis",
        prospect_id=prospect.id,
        max_retries=2,
    )
    await session.flush()
    run.job_id = job.id
    session.add(run)
    await session.commit()
    settings = get_settings().model_copy(update={"groq_api_key": SecretStr("gsk_wrong")})
    reply = httpx.Response(401, json={"error": {"message": "Invalid API Key"}})
    groq = GroqProvider(settings, transport=httpx.MockTransport(lambda _: reply))
    # Real Groq error handling; embeddings stay on the test double (same vector collection).
    broken = CappedProvider()
    broken.generate = groq.generate  # type: ignore[method-assign]
    monkeypatch.setattr("app.services.analysis_pipeline.get_ai_provider", lambda: broken)
    delay = await run_job(
        job.id, tasks_analysis.run_analysis.handler, {"analysis_run_id": str(run.id)}
    )
    assert delay is None
    await session.reset()
    failed = await session.get_one(Job, job.id)
    assert (failed.status, failed.safe_error_code) == (JobStatus.FAILED, "ai_auth_failed")
    assert failed.safe_error_message == "The AI provider rejected the API key"
    stored = await session.get_one(AnalysisRun, run.id)
    assert (stored.status, stored.safe_error_code) == (AnalysisRunStatus.FAILED, "ai_auth_failed")
    assert (await session.get_one(Prospect, prospect.id)).status == ProspectStatus.QUALIFIED


async def test_reindex_queues_current_sources_once_and_they_index(
    session: AsyncSession, make_workspace: MakeWorkspace
) -> None:
    ws = await make_workspace(slug="reindex-ws")
    prospect = await make_prospect(session, ws)
    spec = {
        "key": "r1",
        "title": "r.pdf",
        "source_type": "pdf",
        "blocks": [{"kind": "paragraph", "text": "Claims must be triaged within one day."}],
    }
    doc = build_document(ws, prospect.id, spec)
    key = Keys.extracted(ws, prospect.id, doc.source_id, 1)
    storage = get_storage()
    await storage.put_bytes(
        storage.uploads, key, doc.model_dump_json().encode(), "application/json"
    )
    common = {"workspace_id": ws, "prospect_id": prospect.id, "extension": "pdf"}

    def document(source_id: uuid.UUID, **kw: Any) -> Document:
        return Document(
            id=source_id,
            original_filename="r.pdf",
            content_type="application/pdf",
            declared_size=10,
            object_key=f"k/{source_id}",
            revision=1,
            block_count=1,
            extracted_object_key=key,
            **{**common, "status": DocumentStatus.EXTRACTED, **kw},
        )

    session.add_all(
        [
            document(doc.source_id),
            document(uuid.uuid4(), status=DocumentStatus.REJECTED),
            document(uuid.uuid4(), deleted_at=datetime.now(UTC)),
        ]
    )
    crawl = job_service.create_job(
        session, workspace_id=ws, job_type="website_crawl", task_name="x", queue="crawl"
    )
    again = job_service.create_job(
        session, workspace_id=ws, job_type="website_crawl", task_name="x", queue="crawl"
    )
    await session.flush()
    pages = [
        CrawlPage(
            id=uuid.uuid4(),
            workspace_id=ws,
            prospect_id=prospect.id,
            job_id=job.id,
            url="https://example.com/",
            final_url="https://example.com/",
            status=CrawlPageStatus.FETCHED,
            extracted_object_key=f"page-{n}",
            fetched_at=datetime(2026, 1, n, tzinfo=UTC),
        )
        for n, job in ((1, crawl), (2, again))
    ]
    session.add_all(pages)
    await session.commit()
    await add_capability(session, ws, "claims-core", "Claims workflow platform")
    await add_capability(session, ws, "draft-one", "Draft record", CapabilityStatus.DRAFT)

    first = await reindex_all(sessionmaker())
    assert first["reindex-ws"] == {"documents": 1, "pages": 1, "capabilities": 1, "skipped": 0}
    second = await reindex_all(sessionmaker())
    assert second["reindex-ws"] == {"documents": 0, "pages": 0, "capabilities": 0, "skipped": 3}

    events = (
        await session.scalars(select(OutboxEvent).where(OutboxEvent.task_name == INDEX_SOURCE_TASK))
    ).all()
    requests = [IndexSourceRequest.model_validate(e.payload) for e in events]
    assert {r.workspace_id for r in requests} == {ws}
    assert {r.source_id for r in requests} == {doc.source_id, pages[1].id}  # newest page only
    (event,) = [e for e in events if e.payload["source_id"] == str(doc.source_id)]
    payload = {k: v for k, v in event.payload.items() if k != "job_id"}
    assert event.job_id is not None
    await run_job(event.job_id, tasks_rag.index_source.handler, payload)
    await session.reset()
    assert (await session.get_one(Job, event.job_id)).status == JobStatus.SUCCEEDED
    chunks = await session.scalar(
        select(func.count())
        .select_from(KnowledgeChunk)
        .where(KnowledgeChunk.source_id == doc.source_id)
    )
    assert chunks == 1
