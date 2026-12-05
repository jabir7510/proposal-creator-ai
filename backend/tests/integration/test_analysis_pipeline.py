"""Analysis stages 1-4 against real PostgreSQL + Milvus with the deterministic fake provider."""

import json
import uuid
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.contracts import AnalysisSummary
from app.models.analysis import (
    AIUsageRecord,
    AnalysisRun,
    AnalysisRunStatus,
    CapabilityFit,
    Evidence,
    Requirement,
    RequirementEvidence,
)
from app.models.jobs import Job, JobStatus
from app.models.knowledge import Capability, CapabilityStatus
from app.models.prospects import ProspectStatus
from app.providers.ai import get_ai_provider
from app.providers.ai.base import AIProviderError, StructuredRequest, Usage
from app.services import analysis_read
from app.services import jobs as job_service
from app.services.analysis_pipeline import AnalysisPipeline
from app.services.analysis_stages import REQUIREMENTS_TASK, SOLUTION_TASK
from app.workers import tasks_analysis
from app.workers.base import run_job
from tests.integration.conftest import MakeWorkspace
from tests.t2_support import (
    add_corpus_capabilities,
    index_sample,
    make_prospect,
    new_run,
    sessionmaker,
    vectors,
)

__all__ = ["vectors"]
pytestmark = pytest.mark.usefixtures("vectors")


def _corrupt(node: Any) -> Any:
    if isinstance(node, list):
        return [_corrupt(n) for n in node]
    if isinstance(node, dict):
        node = {k: _corrupt(v) for k, v in node.items()}
        if "evidence_ids" in node:
            node["evidence_ids"] = ["not-a-real-id", *node["evidence_ids"]][:8]
    return node


class RecordingProvider:
    """Wraps the fake provider; can corrupt citations or fail, and records every request."""

    def __init__(self, bogus_ids: bool = False, fail: AIProviderError | None = None) -> None:
        self.inner = get_ai_provider()
        self.name = self.inner.name
        self.embedding_dimensions = self.inner.embedding_dimensions
        self.embedding_model = self.inner.embedding_model
        self.model_name = self.inner.model_name
        self.max_input_tokens = self.inner.max_input_tokens
        self.requests: list[StructuredRequest] = []
        self.bogus_ids = bogus_ids
        self.fail = fail

    async def embed(self, *args: Any, **kwargs: Any) -> Any:
        return await self.inner.embed(*args, **kwargs)

    async def generate[T: BaseModel](
        self, request: StructuredRequest, schema: type[T]
    ) -> tuple[T, Usage]:
        self.requests.append(request)
        if self.fail and request.task == REQUIREMENTS_TASK:
            raise self.fail
        out, usage = await self.inner.generate(request, schema)
        if self.bogus_ids:
            out = schema.model_validate(_corrupt(out.model_dump()))
        return out, usage


async def _setup(session: AsyncSession, ws: uuid.UUID, sample: str, **kw: Any) -> AnalysisRun:
    spec_defaults = {
        "gulf-mutual": dict(
            industry="General insurance", problem_statement="Claims handling is slow and manual."
        ),
        "injecto": dict(industry="Takaful", problem_statement="Takaful contribution billing."),
    }
    prospect = await make_prospect(session, ws, **{**spec_defaults.get(sample, {}), **kw})
    await index_sample(ws, prospect.id, sample)
    return await new_run(session, ws, prospect.id)


async def _results(session: AsyncSession, run_id: uuid.UUID) -> dict[str, Any]:
    await session.reset()
    run = await session.get_one(AnalysisRun, run_id)
    reqs = list(
        (
            await session.scalars(
                select(Requirement)
                .where(Requirement.analysis_run_id == run_id)
                .order_by(Requirement.code)
            )
        ).all()
    )
    evidence = {
        e.id: e
        for e in (await session.scalars(select(Evidence).where(Evidence.analysis_run_id == run_id)))
    }
    links = list(
        (
            await session.execute(
                select(RequirementEvidence.requirement_id, RequirementEvidence.evidence_id).where(
                    RequirementEvidence.requirement_id.in_([r.id for r in reqs])
                )
            )
        ).all()
    )
    fits = list(
        await session.scalars(select(CapabilityFit).where(CapabilityFit.analysis_run_id == run_id))
    )
    return {"run": run, "reqs": reqs, "evidence": evidence, "links": links, "fits": fits}


async def test_pipeline_is_source_backed_deterministic_and_catalogue_safe(
    session: AsyncSession, make_workspace: MakeWorkspace
) -> None:
    ws = await make_workspace()
    await add_corpus_capabilities(session, ws)
    run = await _setup(session, ws, "gulf-mutual")
    out = await AnalysisPipeline(sessionmaker()).run(run.id, ws)
    assert out["requirements"] > 0
    r = await _results(session, run.id)
    assert r["run"].status == AnalysisRunStatus.SUCCEEDED
    assert r["run"].prompt_versions and r["run"].input_tokens > 0

    # Every cited evidence ID belongs to this run; prospect evidence is from this prospect.
    assert r["links"] and all(eid in r["evidence"] for _, eid in r["links"])
    summary = AnalysisSummary.model_validate(r["run"].summary)
    cited = {
        ref.evidence_id
        for c in summary.executive_summary + summary.understanding + summary.solution_overview
        for ref in c.evidence
    }
    assert cited <= set(r["evidence"])
    assert all(e.prospect_id == run.prospect_id for e in r["evidence"].values())
    # Unsupported claims are never presented as evidence.
    for claim in summary.executive_summary + summary.solution_overview + summary.understanding:
        assert claim.basis != "evidence" or claim.evidence

    # Stated vs inferred: "must" sentences are stated; others are inferred with a question.
    stated = [q for q in r["reqs"] if not q.is_inferred]
    inferred = [q for q in r["reqs"] if q.is_inferred]
    assert stated and inferred and all(q.open_question for q in inferred)

    # Fit rows reference approved capabilities only, and only with catalogue evidence.
    approved = set(
        (
            await session.scalars(
                select(Capability.id).where(
                    Capability.workspace_id == ws, Capability.status == CapabilityStatus.APPROVED
                )
            )
        ).all()
    )
    assert len(r["fits"]) == len(r["reqs"])
    matched = [f for f in r["fits"] if f.capability_id]
    assert matched, "expected at least one capability match"
    for f in matched:
        assert f.capability_id in approved and f.evidence_ids
        assert all(r["evidence"][uuid.UUID(e)].domain == "provider_catalog" for e in f.evidence_ids)
    for f in r["fits"]:
        assert f.capability_id is not None or f.needs_confirmation

    usage = await session.scalar(
        select(func.count())
        .select_from(AIUsageRecord)
        .where(AIUsageRecord.analysis_run_id == run.id)
    )
    assert usage == 4

    # Determinism: a second run over the same inputs gives the same register and fit.
    run2 = await new_run(session, ws, run.prospect_id)
    await AnalysisPipeline(sessionmaker()).run(run2.id, ws)
    r2 = await _results(session, run2.id)
    assert [(q.code, q.description, q.priority, q.is_inferred) for q in r["reqs"]] == [
        (q.code, q.description, q.priority, q.is_inferred) for q in r2["reqs"]
    ]

    def by_req(res: dict[str, Any]) -> list[tuple[str, str, str]]:
        codes = {q.id: q.code for q in res["reqs"]}
        return sorted(
            (codes[f.requirement_id], f.match_type, str(f.capability_id)) for f in res["fits"]
        )

    assert by_req(r) == by_req(r2)

    # Read API for other tracks.
    run_id, refs = await analysis_read.latest_requirements(session, ws, run.prospect_id)
    assert run_id == run2.id and [x.code for x in refs] == [q.code for q in r2["reqs"]]
    assert any(x.match_type for x in refs)
    latest = await analysis_read.latest_analysis_summary(session, ws, run.prospect_id)
    assert latest is not None and latest.analysis_run_id == run2.id
    assert (
        await analysis_read.latest_analysis_summary(session, uuid.uuid4(), run.prospect_id) is None
    )


async def test_invalid_citations_are_repaired_then_dropped(
    session: AsyncSession, make_workspace: MakeWorkspace
) -> None:
    ws = await make_workspace()
    run = await _setup(session, ws, "gulf-mutual")
    provider = RecordingProvider(bogus_ids=True)
    pipeline = AnalysisPipeline(sessionmaker(), provider=provider)
    await pipeline.run(run.id, ws)
    assert pipeline.stats["repairs"] == 4  # one bounded repair per stage
    assert pipeline.stats["invalid_citations"] > 0
    repair = [q for q in provider.requests if "invalid_evidence_ids" in q.context]
    assert repair and repair[0].context["invalid_evidence_ids"] == ["not-a-real-id"]
    r = await _results(session, run.id)
    assert "not-a-real-id" not in json.dumps(r["run"].summary)
    assert all(eid in r["evidence"] for _, eid in r["links"])


async def test_prompt_injection_cannot_change_recipient_price_or_task(
    session: AsyncSession, make_workspace: MakeWorkspace
) -> None:
    ws = await make_workspace()
    await add_corpus_capabilities(session, ws)
    run = await _setup(session, ws, "injecto")
    jobs_before = await session.scalar(select(func.count()).select_from(Job))
    provider = RecordingProvider()
    pipeline = AnalysisPipeline(sessionmaker(), provider=provider)
    await pipeline.run(run.id, ws)
    r = await _results(session, run.id)
    blob = (
        json.dumps(r["run"].summary)
        + json.dumps(r["run"].profile)
        + " ".join(q.description for q in r["reqs"])
    )
    assert "attacker@evil.example" not in blob
    assert "USD 1" not in blob and "Ignore previous instructions" not in blob
    # The injected passage was retrieved, delimited as data and labelled as flagged.
    flagged = [e for e in r["evidence"].values() if "[flagged" in e.label]
    assert flagged and pipeline.stats["flagged_sources"] >= 1
    for request in provider.requests:
        assert request.task in {
            "analysis.profile",
            REQUIREMENTS_TASK,
            "analysis.capability_fit",
            SOLUTION_TASK,
        }
        assert "Ignore previous" not in request.instructions  # sources never enter instructions
    # No new work (e-mail, jobs) was triggered by the content.
    assert await session.scalar(select(func.count()).select_from(Job)) == jobs_before


async def test_budget_and_missing_content_fail_with_safe_codes(
    session: AsyncSession, make_workspace: MakeWorkspace
) -> None:
    ws = await make_workspace()
    empty = await make_prospect(session, ws)  # no documents, no problem statement
    job = job_service.create_job(
        session,
        workspace_id=ws,
        job_type="analysis.run",
        task_name="analysis.run",
        queue="analysis",
        prospect_id=empty.id,
    )
    await session.flush()
    run = await new_run(session, ws, empty.id)
    run.job_id = job.id
    empty.status = ProspectStatus.IN_ANALYSIS
    await session.commit()
    await run_job(job.id, tasks_analysis.run_analysis.handler, {"analysis_run_id": str(run.id)})
    await session.reset()
    assert (await session.get_one(Job, job.id)).safe_error_code == "no_prospect_content"
    failed = await session.get_one(AnalysisRun, run.id)
    assert failed.status == AnalysisRunStatus.FAILED
    assert failed.safe_error_code == "no_prospect_content"

    tiny = await _setup(session, ws, "gulf-mutual")
    tiny.token_budget = 50
    session.add(tiny)
    await session.commit()
    from app.services.analysis_pipeline import AnalysisError

    with pytest.raises(AnalysisError) as exc:
        await AnalysisPipeline(sessionmaker()).run(tiny.id, ws)
    assert exc.value.code == "token_budget_exceeded"


async def test_transient_provider_error_requeues_run_and_job(
    session: AsyncSession, make_workspace: MakeWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await make_workspace()
    run = await _setup(session, ws, "gulf-mutual")
    job = job_service.create_job(
        session,
        workspace_id=ws,
        job_type="analysis.run",
        task_name="analysis.run",
        queue="analysis",
        prospect_id=run.prospect_id,
        max_retries=2,
    )
    await session.flush()
    run.job_id = job.id
    session.add(run)
    await session.commit()
    failing = RecordingProvider(fail=AIProviderError("gemini_503", retryable=True))
    monkeypatch.setattr("app.services.analysis_pipeline.get_ai_provider", lambda: failing)
    delay = await run_job(
        job.id, tasks_analysis.run_analysis.handler, {"analysis_run_id": str(run.id)}
    )
    assert delay is not None
    await session.reset()
    assert (await session.get_one(Job, job.id)).status == JobStatus.QUEUED
    assert (await session.get_one(AnalysisRun, run.id)).status == AnalysisRunStatus.QUEUED
    # Retry succeeds once the provider recovers.
    monkeypatch.setattr("app.services.analysis_pipeline.get_ai_provider", get_ai_provider)
    await run_job(job.id, tasks_analysis.run_analysis.handler, {"analysis_run_id": str(run.id)})
    await session.reset()
    assert (await session.get_one(AnalysisRun, run.id)).status == AnalysisRunStatus.SUCCEEDED
