"""Fixtures and builders for the RAG/analysis tests (track T2).

Import the fixtures into a test module (`from tests.t2_support import vectors`) so pytest
registers them. Milvus tests use a per-run collection that is dropped afterwards.
"""

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.db import session as db_session
from app.domain.contracts import IndexSourceRequest, KnowledgeDomain
from app.models.analysis import (
    AnalysisRun,
    AnalysisRunStatus,
    Evidence,
    Requirement,
    RequirementEvidence,
    RequirementPriority,
)
from app.models.knowledge import Capability, CapabilityKind, CapabilityStatus
from app.models.prospects import LeadSource, Prospect
from app.rag import vector_store
from app.rag.evaluation import build_document, load_corpus
from app.rag.vector_store import VectorRepository
from app.services.capabilities import capability_document
from app.services.knowledge_index import index_document, new_index_request

TEST_COLLECTION = f"proposal_chunks_t2_test_{uuid.uuid4().hex[:8]}"


@pytest.fixture(scope="session")
def vectors() -> Iterator[VectorRepository]:
    """Points the app at a per-run Milvus collection; drops it at the end of the session."""
    previous = os.environ.get("MILVUS_COLLECTION")
    os.environ["MILVUS_COLLECTION"] = TEST_COLLECTION
    get_settings.cache_clear()
    vector_store.get_vector_repository.cache_clear()
    repo = vector_store.get_vector_repository()
    assert repo.collection.startswith(TEST_COLLECTION)
    yield repo
    import asyncio

    asyncio.run(repo.drop_collection())
    if previous is None:
        os.environ.pop("MILVUS_COLLECTION", None)
    else:
        os.environ["MILVUS_COLLECTION"] = previous
    get_settings.cache_clear()
    vector_store.get_vector_repository.cache_clear()


def sessionmaker() -> async_sessionmaker[AsyncSession]:
    return db_session.get_sessionmaker()


async def make_prospect(session: AsyncSession, workspace_id: uuid.UUID, **kw: Any) -> Prospect:
    prospect = Prospect(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        company_name=kw.pop("company_name", f"Prospect {uuid.uuid4().hex[:5]}"),
        lead_source=LeadSource.MANUAL,
        **kw,
    )
    session.add(prospect)
    await session.commit()
    return prospect


async def index_sample(
    workspace_id: uuid.UUID, prospect_id: uuid.UUID, sample: str
) -> list[uuid.UUID]:
    """Indexes the corpus documents of `sample` for this prospect; returns source IDs."""
    spec = next(p for p in load_corpus()["prospects"] if p["key"] == sample)
    ids = []
    for doc_spec in spec["documents"]:
        doc = build_document(workspace_id, prospect_id, doc_spec)
        request = IndexSourceRequest(
            job_id=uuid.uuid4(),
            workspace_id=workspace_id,
            prospect_id=prospect_id,
            domain=KnowledgeDomain.PROSPECT,
            source_type=doc.source_type,
            source_id=doc.source_id,
            source_revision=1,
            extracted_object_key="unused",
        )
        await index_document(sessionmaker(), request, doc)
        ids.append(doc.source_id)
    return ids


async def add_capability(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    key: str,
    summary: str,
    status: CapabilityStatus = CapabilityStatus.APPROVED,
    name: str | None = None,
) -> Capability:
    capability = Capability(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        key=key,
        name=name or key.replace("-", " ").title(),
        kind=CapabilityKind.PRODUCT,
        category="Test",
        summary=summary,
        source_urls=["https://ainsurtek.com/products/"],
        status=status,
        revision=1,
    )
    session.add(capability)
    await session.commit()
    await reindex_capability(capability)
    return capability


async def reindex_capability(capability: Capability) -> None:
    doc = capability_document(capability)
    await index_document(
        sessionmaker(), new_index_request(job_id=uuid.uuid4(), doc=doc, object_key="unused"), doc
    )


async def add_corpus_capabilities(session: AsyncSession, workspace_id: uuid.UUID) -> None:
    for c in load_corpus()["capabilities"]:
        await add_capability(
            session,
            workspace_id,
            c["key"],
            c["summary"] + " " + " ".join(c.get("use_cases", [])),
            CapabilityStatus(c["status"]),
            c["name"],
        )


async def new_run(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID, budget: int = 60_000
) -> AnalysisRun:
    run = AnalysisRun(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        prospect_id=prospect_id,
        status=AnalysisRunStatus.QUEUED,
        provider="fake",
        model="fake-deterministic-v1",
        prompt_versions={},
        token_budget=budget,
    )
    session.add(run)
    await session.commit()
    return run


async def seed_results(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> tuple[AnalysisRun, Requirement, Evidence]:
    """A succeeded run with one evidence row and one requirement, without Milvus."""
    run = AnalysisRun(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        prospect_id=prospect_id,
        status=AnalysisRunStatus.SUCCEEDED,
        provider="fake",
        model="fake-deterministic-v1",
        prompt_versions={},
        token_budget=1000,
        summary={
            "analysis_run_id": None,
            "prospect_name": "Seeded",
        },
        finished_at=datetime.now(UTC),
    )
    run.summary["analysis_run_id"] = str(run.id)
    evidence = Evidence(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        prospect_id=prospect_id,
        analysis_run_id=run.id,
        chunk_id=None,
        domain=KnowledgeDomain.PROSPECT,
        label="Seed.pdf p.1",
        quote="Claims must be automated.",
        location={"page": 1},
    )
    requirement = Requirement(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        prospect_id=prospect_id,
        analysis_run_id=run.id,
        code="REQ-001",
        description="Claims must be automated.",
        category="claims",
        priority=RequirementPriority.MUST,
        confidence=0.9,
        is_inferred=False,
    )
    session.add(run)
    await session.flush()
    session.add(evidence)
    await session.flush()
    requirement.evidence_links = [
        RequirementEvidence(
            workspace_id=workspace_id, requirement_id=requirement.id, evidence_id=evidence.id
        )
    ]
    session.add(requirement)
    await session.commit()
    return run, requirement, evidence


async def drain(it: AsyncIterator[Any]) -> list[Any]:
    return [x async for x in it]
