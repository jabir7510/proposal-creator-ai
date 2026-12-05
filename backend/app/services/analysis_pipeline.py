"""Runs analysis stages 1-4 for one `AnalysisRun` (worker side).

Retrieval: prospect scope and approved-catalogue scope are searched separately and compared only
in the explicit capability-fit stage. Every retrieved passage becomes an `Evidence` row whose ID
is the only citation a model may use. Results are written in one transaction at the end; usage
records are written per stage (tokens were spent even if a later stage fails).

A provider with a per-request limit (`max_input_tokens`) gets smaller, batched requests
(`analysis_capped`); otherwise each stage is one request.

At-least-once safe: a restarted run deletes its own partial evidence and starts again.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.errors import ConflictError
from app.domain.contracts import (
    KnowledgeDomain,
)
from app.models.analysis import (
    AIUsageRecord,
    AnalysisRun,
    AnalysisRunStatus,
    Evidence,
)
from app.models.knowledge import Capability, CapabilityStatus
from app.models.prospects import Prospect, ProspectStatus
from app.providers.ai import get_ai_provider
from app.providers.ai.base import (
    AIProvider,
    AIProviderError,
    SourceText,
    StructuredRequest,
    Usage,
    error_message,
)
from app.rag.chunker import count_tokens
from app.rag.embeddings import EmbeddingService
from app.rag.retrieval import RetrievedChunk, Retriever
from app.rag.vector_store import CatalogScope, ProspectScope, VectorRepository
from app.services import analysis_capped as capped
from app.services import audit
from app.services.analysis_persist import persist_run
from app.services.analysis_stages import (
    CAPPED_INSTRUCTIONS,
    CAPPED_PROMPT_VERSIONS,
    FIT_TASK,
    INSTRUCTIONS,
    PROFILE_TASK,
    PROMPT_VERSIONS,
    REQUIREMENTS_TASK,
    SOLUTION_TASK,
    FitOut,
    FitRowOut,
    ProfileOut,
    RequirementsOut,
    SolutionOut,
    cited_ids,
    enforce_citations,
    looks_like_injection,
    scrub,
)

log = structlog.get_logger("analysis")
MAX_CITATION_REPAIRS = 1
QUOTE_CHARS = 1500
FOCUS_QUERIES = (
    "business requirements and objectives",
    "current systems, integrations and data migration",
    "regulatory compliance, security, privacy and data residency",
    "pain points, problems and constraints",
    "volumes, users, channels and performance expectations",
)
RUN_ALLOWED: dict[AnalysisRunStatus, frozenset[AnalysisRunStatus]] = {
    AnalysisRunStatus.QUEUED: frozenset({AnalysisRunStatus.RUNNING, AnalysisRunStatus.FAILED}),
    AnalysisRunStatus.RUNNING: frozenset(
        {AnalysisRunStatus.SUCCEEDED, AnalysisRunStatus.FAILED, AnalysisRunStatus.QUEUED}
    ),
    AnalysisRunStatus.SUCCEEDED: frozenset(),
    AnalysisRunStatus.FAILED: frozenset(),
}


class AnalysisError(Exception):
    """Permanent failure with a safe code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


def transition_run(run: AnalysisRun, new_status: AnalysisRunStatus) -> None:
    if new_status not in RUN_ALLOWED[run.status]:
        raise ConflictError(
            f"Analysis run cannot move from {run.status.value} to {new_status.value}",
            code="invalid_analysis_transition",
        )
    now = datetime.now(UTC)
    if new_status == AnalysisRunStatus.RUNNING:
        run.started_at = run.started_at or now
    if new_status in (AnalysisRunStatus.SUCCEEDED, AnalysisRunStatus.FAILED):
        run.finished_at = now
    run.status = new_status


class _Budget:
    def __init__(self, total: int) -> None:
        self.total = total
        self.used = 0

    def stage_allowance(self, stages_left: int) -> int:
        remaining = self.total - self.used
        if remaining <= 0:
            raise AnalysisError("token_budget_exceeded", "The analysis token budget was used up")
        return remaining // max(1, stages_left)


def _fit_sources(
    sources: list[SourceText], instructions: str, context: dict[str, Any], allowance: int
) -> tuple[tuple[SourceText, ...], int]:
    """Keeps the best-ranked sources that fit the stage allowance; returns (kept, dropped)."""
    overhead = count_tokens(instructions) + count_tokens(str(context)) + 600  # system policy
    kept: list[SourceText] = []
    used = overhead
    for source in sources:
        cost = count_tokens(source.text) + 20
        if used + cost > allowance:
            continue
        kept.append(source)
        used += cost
    if overhead > allowance:
        raise AnalysisError("token_budget_exceeded", "The analysis input exceeds its budget")
    return tuple(kept), len(sources) - len(kept)


@dataclass
class _Catalog:
    """Catalogue sources collected so far, with the capability each one belongs to."""

    by_chunk: dict[uuid.UUID, SourceText] = field(default_factory=dict)
    key_by_ref: dict[str, str] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)

    @property
    def sources(self) -> list[SourceText]:
        return list(self.by_chunk.values())


def _fit_context(
    context: dict[str, Any],
    requirements: list[dict[str, Any]],
    sources: list[SourceText],
    catalog: _Catalog,
) -> dict[str, Any]:
    key_by_ref = {s.ref: catalog.key_by_ref[s.ref] for s in sources if s.ref in catalog.key_by_ref}
    return {
        **context,
        "requirements": [
            {k: r[k] for k in ("code", "description", "category", "priority")} for r in requirements
        ],
        "approved_capabilities": [
            {"key": k, "name": catalog.names[k]} for k in dict.fromkeys(key_by_ref.values())
        ],
        "catalog_refs": key_by_ref,
    }


class AnalysisPipeline:
    def __init__(
        self,
        sm: async_sessionmaker[AsyncSession],
        provider: AIProvider | None = None,
        vectors: VectorRepository | None = None,
        progress: Callable[[int, str], Awaitable[None]] | None = None,
    ) -> None:
        self.sm = sm
        self._progress = progress
        self.provider = provider or get_ai_provider()
        self.embeddings = EmbeddingService(sm, self.provider)
        self.retriever = Retriever(sm, self.embeddings, vectors)
        self.settings = get_settings()
        self.cap = self.provider.max_input_tokens
        self.instructions = INSTRUCTIONS if self.cap is None else CAPPED_INSTRUCTIONS
        self.versions = PROMPT_VERSIONS if self.cap is None else CAPPED_PROMPT_VERSIONS
        self.stats: dict[str, int] = {
            "invalid_citations": 0,
            "downgraded": 0,
            "repairs": 0,
            "scrubbed": 0,
            "flagged_sources": 0,
            "dropped_sources": 0,
            "batches": 0,
            "unassessed_requirements": 0,
        }

    # ------------------------------------------------------------------ model calls

    async def _call[T: BaseModel](
        self,
        run: AnalysisRun,
        budget: _Budget,
        stages_left: int,
        task: str,
        schema: type[T],
        sources: list[SourceText],
        context: dict[str, Any],
    ) -> T:
        allowance = budget.stage_allowance(stages_left)
        instructions = self.instructions[task]
        if self.cap is None:
            kept, dropped = _fit_sources(sources, instructions, context, allowance)
        else:
            limit = min(allowance, self.cap)
            used = capped.overhead(task, instructions, context, schema)
            if used > self.cap:
                raise AnalysisError("ai_request_too_large", error_message("ai_request_too_large"))
            if used > limit:
                raise AnalysisError(
                    "token_budget_exceeded", "The analysis input exceeds its budget"
                )
            kept, dropped = capped.fit_sources(sources, used, limit)
        self.stats["dropped_sources"] += dropped
        allowed = {s.ref for s in kept}
        request = StructuredRequest(
            task=task,
            prompt_version=self.versions[task],
            instructions=instructions,
            sources=kept,
            context=context,
            reasoning=task in (FIT_TASK, SOLUTION_TASK),
        )
        output: T | None = None
        log.info(
            "analysis_stage_started",
            run_id=str(run.id),
            task=task,
            sources=len(kept),
            dropped_sources=dropped,
        )
        for attempt in range(MAX_CITATION_REPAIRS + 1):
            try:
                output, usage = await self.provider.generate(request, schema)
            except AIProviderError as exc:
                if exc.usage is not None:  # tokens were spent even though the call failed
                    await self._record_usage(run, task, exc.usage, sources=kept)
                    budget.used += exc.usage.input_tokens
                raise
            await self._record_usage(run, task, usage, sources=kept)
            budget.used += usage.input_tokens or sum(count_tokens(s.text) for s in kept)
            log.info(
                "analysis_stage_finished",
                run_id=str(run.id),
                task=task,
                model=usage.model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            )
            invalid = cited_ids(output.model_dump()) - allowed
            if not invalid:
                break
            if attempt < MAX_CITATION_REPAIRS:
                self.stats["repairs"] += 1
                request = StructuredRequest(
                    task=task,
                    prompt_version=self.versions[task],
                    instructions=instructions
                    + " Your previous answer cited evidence IDs that were not provided. Cite only "
                    "the refs of the given sources.",
                    sources=kept,
                    context={**context, "invalid_evidence_ids": sorted(invalid)[:20]},
                    reasoning=request.reasoning,
                )
        if output is None:  # pragma: no cover - the loop runs at least once
            raise AnalysisError("no_output", "The AI provider returned no output")
        data, stats = enforce_citations(output.model_dump(), allowed)
        data, scrubbed = scrub(data)
        self.stats["invalid_citations"] += stats["invalid_citations"]
        self.stats["downgraded"] += stats["downgraded"]
        self.stats["scrubbed"] += scrubbed
        return schema.model_validate(data)

    async def _record_usage(
        self, run: AnalysisRun, task: str, usage: Usage, sources: tuple[SourceText, ...]
    ) -> None:
        input_tokens = usage.input_tokens or sum(count_tokens(s.text) for s in sources)
        async with self.sm() as session:
            session.add(
                AIUsageRecord(
                    workspace_id=run.workspace_id,
                    analysis_run_id=run.id,
                    task=task,
                    prompt_version=self.versions[task],
                    provider=self.provider.name,
                    model=usage.model,
                    input_tokens=input_tokens,
                    output_tokens=usage.output_tokens,
                )
            )
            await session.commit()
        run.input_tokens += input_tokens
        run.output_tokens += usage.output_tokens

    # ------------------------------------------------------------------ evidence

    def _evidence(self, run: AnalysisRun, chunk: RetrievedChunk) -> tuple[Evidence, SourceText]:
        flagged = looks_like_injection(chunk.text)
        self.stats["flagged_sources"] += flagged
        # Labels come from file names and titles (untrusted): no quotes inside the attribute.
        label = chunk.label.replace('"', "'") + (
            " [flagged: contains instruction-like text]" if flagged else ""
        )
        evidence = Evidence(
            id=uuid.uuid4(),
            workspace_id=run.workspace_id,
            prospect_id=run.prospect_id,
            analysis_run_id=run.id,
            chunk_id=chunk.chunk_id,
            domain=chunk.domain,
            source_type=chunk.source_type,
            source_id=chunk.source_id,
            label=label[:300],
            quote=chunk.text[:QUOTE_CHARS],
            location=chunk.location,
            score=chunk.score,
        )
        return evidence, SourceText(ref=str(evidence.id), label=label, text=chunk.text)

    # ------------------------------------------------------------------ run

    async def run(self, run_id: uuid.UUID, workspace_id: uuid.UUID) -> dict[str, Any]:
        async with self.sm() as session:
            run = await session.scalar(
                select(AnalysisRun)
                .where(AnalysisRun.workspace_id == workspace_id, AnalysisRun.id == run_id)
                .with_for_update()
            )
            if run is None:
                raise AnalysisError("analysis_run_not_found", "Analysis run not found")
            if run.status in (AnalysisRunStatus.SUCCEEDED, AnalysisRunStatus.FAILED):
                return {"analysis_run_id": str(run.id), "status": run.status.value}
            prospect = await session.scalar(
                select(Prospect).where(
                    Prospect.workspace_id == workspace_id, Prospect.id == run.prospect_id
                )
            )
            if prospect is None:
                raise AnalysisError("prospect_not_found", "Prospect not found")
            if run.status == AnalysisRunStatus.QUEUED:
                transition_run(run, AnalysisRunStatus.RUNNING)
            # Restarted attempt: discard partial evidence of an earlier attempt.
            await session.execute(
                delete(Evidence).where(
                    Evidence.workspace_id == workspace_id, Evidence.analysis_run_id == run.id
                )
            )
            run.provider = self.provider.name
            run.prompt_versions = dict(self.versions)
            run.input_tokens = run.output_tokens = 0
            await session.commit()
            session.expunge(run)
            session.expunge(prospect)
        return await self._execute(run, prospect)

    async def _execute(self, run: AnalysisRun, prospect: Prospect) -> dict[str, Any]:
        budget = _Budget(run.token_budget)
        evidence_rows: dict[str, Evidence] = {}

        # Retrieval: prospect scope only.
        queries = [q for q in (prospect.problem_statement or "",) if q] + [
            f"{prospect.industry or 'insurance'} {q}" for q in FOCUS_QUERIES
        ]
        prospect_chunks = await self.retriever.search(
            ProspectScope(run.workspace_id, run.prospect_id),
            queries,
            top_k=self.settings.rag_top_k * 2,
        )
        prospect_sources: list[SourceText] = []
        for chunk in prospect_chunks:
            ev, src = self._evidence(run, chunk)
            evidence_rows[src.ref] = ev
            prospect_sources.append(src)
        if prospect.problem_statement:
            intake = Evidence(
                id=uuid.uuid4(),
                workspace_id=run.workspace_id,
                prospect_id=run.prospect_id,
                analysis_run_id=run.id,
                chunk_id=None,
                domain=KnowledgeDomain.PROSPECT,
                source_type=None,
                source_id=prospect.id,
                label="Lead intake record",
                quote=prospect.problem_statement[:QUOTE_CHARS],
                location={},
                score=0.0,
            )
            evidence_rows[str(intake.id)] = intake
            flagged = looks_like_injection(prospect.problem_statement)
            intake_source = SourceText(
                ref=str(intake.id),
                label="Lead intake record"
                + (" [flagged: contains instruction-like text]" if flagged else ""),
                text=prospect.problem_statement,
            )
            # Capped requests drop from the bottom: the intake record must not be the first to go.
            position = len(prospect_sources) if self.cap is None else 0
            prospect_sources.insert(position, intake_source)
        if not prospect_sources:
            raise AnalysisError(
                "no_prospect_content",
                "No indexed documents, pages or problem statement for this prospect",
            )
        context = {
            "company_name": prospect.company_name,
            "industry": prospect.industry,
            "region": prospect.region,
            "website": prospect.website,
        }

        # Stage 1: profile.
        profile = await self._call(
            run, budget, 4, PROFILE_TASK, ProfileOut, prospect_sources, context
        )
        await self._progress_hook(30, "requirements")

        # Stage 2: requirement register.
        raw = (
            await self._requirements(run, budget, prospect_sources, context, profile)
            if self.cap is not None
            else [
                r.model_dump()
                for r in (
                    await self._call(
                        run,
                        budget,
                        3,
                        REQUIREMENTS_TASK,
                        RequirementsOut,
                        prospect_sources,
                        {
                            **context,
                            "profile": profile.model_dump(
                                include={"fields", "missing_information"}
                            ),
                        },
                    )
                ).requirements
            ]
        )
        requirements = [{**r, "code": f"REQ-{i:03d}"} for i, r in enumerate(raw, 1)]
        await self._progress_hook(50, "capability_fit")

        # Stage 3: capability fit against APPROVED capabilities only.
        catalog = _Catalog()
        if self.cap is not None:
            rows = await self._fit_batches(
                run, budget, context, requirements, queries, catalog, evidence_rows
            )
        else:
            descriptions = [r["description"] for r in requirements] or queries
            found: dict[uuid.UUID, RetrievedChunk] = {}
            for start in range(0, len(descriptions), 8):
                for chunk in await self.retriever.search(
                    CatalogScope(run.workspace_id),
                    descriptions[start : start + 8],
                    top_k=self.settings.rag_top_k,
                ):
                    found.setdefault(chunk.chunk_id, chunk)
                if len(found) >= 24:
                    break
            sources = self._add_catalog(run, list(found.values())[:24], catalog, evidence_rows)
            fit_out = await self._call(
                run,
                budget,
                2,
                FIT_TASK,
                FitOut,
                sources,
                _fit_context(context, requirements, sources, catalog),
            )
            rows = fit_out.rows
        fits = await self._validated_fits(run, rows, requirements, catalog.key_by_ref)
        await self._progress_hook(75, "solution_design")

        # Stage 4: solution design.
        if self.cap is None:
            solution_sources = prospect_sources[:10] + catalog.sources[:6]
            solution_context = {
                **context,
                "requirements": [
                    {
                        k: r[k]
                        for k in (
                            "code",
                            "description",
                            "category",
                            "priority",
                            "is_inferred",
                            "evidence_ids",
                        )
                    }
                    for r in requirements
                ],
                "fit": [
                    {
                        "requirement_code": f["requirement_code"],
                        "capability_name": f["capability_name"],
                        "match_type": f["match_type"],
                        "needs_confirmation": f["needs_confirmation"],
                    }
                    for f in fits
                ],
            }
        else:
            solution_sources = capped.interleave(prospect_sources[:10], catalog.sources[:6])
            fixed = capped.overhead(
                SOLUTION_TASK, self.instructions[SOLUTION_TASK], context, SolutionOut
            )
            # The context may use up to 60% of what is left; the rest is for sources.
            solution_context = capped.solution_context(
                context, requirements, fits, (self.cap - fixed) * 3 // 5
            )
        solution = await self._call(
            run, budget, 1, SOLUTION_TASK, SolutionOut, solution_sources, solution_context
        )
        await self._progress_hook(90, "saving")
        return await persist_run(
            self.sm,
            self.provider.name,
            self.stats,
            transition_run,
            run,
            prospect,
            profile,
            requirements,
            fits,
            solution,
            evidence_rows,
        )

    def _add_catalog(
        self,
        run: AnalysisRun,
        chunks: list[RetrievedChunk],
        catalog: "_Catalog",
        evidence_rows: dict[str, Evidence],
    ) -> list[SourceText]:
        """Catalogue sources for these chunks; a chunk seen before keeps its evidence ID."""
        sources = []
        for chunk in chunks:
            source = catalog.by_chunk.get(chunk.chunk_id)
            if source is None:
                evidence, source = self._evidence(run, chunk)
                evidence_rows[source.ref] = evidence
                catalog.by_chunk[chunk.chunk_id] = source
                if chunk.capability_key:
                    catalog.key_by_ref[source.ref] = chunk.capability_key
                    catalog.names[chunk.capability_key] = (
                        chunk.capability_name or chunk.capability_key
                    )
            sources.append(source)
        return sources

    # ------------------------------------------------------------------ capped stages

    async def _requirements(
        self,
        run: AnalysisRun,
        budget: _Budget,
        sources: list[SourceText],
        context: dict[str, Any],
        profile: ProfileOut,
    ) -> list[dict[str, Any]]:
        assert self.cap is not None  # noqa: S101
        dumped = profile.model_dump(include={"fields", "missing_information"})
        compact = capped.compact_profile(dumped["fields"], dumped["missing_information"], 900)
        full = {**context, "profile": compact}
        used = capped.overhead(
            REQUIREMENTS_TASK, self.instructions[REQUIREMENTS_TASK], full, RequirementsOut
        )
        batches, dropped = capped.pack_sources(
            sources, used, self.cap, capped.MAX_REQUIREMENT_BATCHES
        )
        self.stats["dropped_sources"] += dropped
        if not batches:
            raise AnalysisError("ai_request_too_large", error_message("ai_request_too_large"))
        allowance = budget.stage_allowance(3)
        started = budget.used
        results: list[list[dict[str, Any]]] = []

        async def ask(batch: list[SourceText]) -> None:
            try:
                out = await self._call(
                    run, budget, 1, REQUIREMENTS_TASK, RequirementsOut, batch, full
                )
            except AIProviderError as exc:
                if exc.code != "ai_output_truncated" or len(batch) < 2:
                    raise
                half = len(batch) // 2
                await ask(batch[:half])
                await ask(batch[half:])
                return
            self.stats["batches"] += 1
            results.append([r.model_dump() for r in out.requirements])

        for i, batch in enumerate(batches):
            if results and budget.used - started >= allowance:
                self.stats["dropped_sources"] += sum(len(b) for b in batches[i:])
                break
            await ask(batch)
            await self._progress_hook(30 + 18 * (i + 1) // len(batches), "requirements")
        return capped.merge_requirements(results)

    async def _fit_batches(
        self,
        run: AnalysisRun,
        budget: _Budget,
        context: dict[str, Any],
        requirements: list[dict[str, Any]],
        queries: list[str],
        catalog: "_Catalog",
        evidence_rows: dict[str, Evidence],
    ) -> list[FitRowOut]:
        assert self.cap is not None  # noqa: S101
        cap = self.cap
        size = capped.FIT_BATCH_SIZE
        batches = [requirements[i : i + size] for i in range(0, len(requirements), size)]
        allowance = budget.stage_allowance(2)
        started = budget.used
        rows: list[FitRowOut] = []

        async def ask(batch: list[dict[str, Any]]) -> None:
            chunks = await self.retriever.search(
                CatalogScope(run.workspace_id),
                [r["description"] for r in batch] or queries,
                top_k=capped.FIT_SOURCES_PER_BATCH,
            )
            sources = self._add_catalog(
                run, chunks[: capped.FIT_SOURCES_PER_BATCH], catalog, evidence_rows
            )
            # Sources and the capability list that goes with them must fit together.
            while True:
                full = _fit_context(context, batch, sources, catalog)
                used = capped.overhead(FIT_TASK, self.instructions[FIT_TASK], full, FitOut)
                if not sources or used + sum(map(capped.source_cost, sources)) <= cap:
                    break
                sources = sources[:-1]
                self.stats["dropped_sources"] += 1
            try:
                out = await self._call(run, budget, 1, FIT_TASK, FitOut, sources, full)
            except AIProviderError as exc:
                if exc.code != "ai_output_truncated" or len(batch) < 2:
                    raise
                half = len(batch) // 2
                await ask(batch[:half])
                await ask(batch[half:])
                return
            self.stats["batches"] += 1
            codes = {r["code"] for r in batch}
            rows.extend(row for row in out.rows if row.requirement_code in codes)

        for i, batch in enumerate(batches or [[]]):
            # Requirements left over are listed as needing confirmation by `_validated_fits`.
            if i and budget.used - started >= allowance:
                self.stats["unassessed_requirements"] += sum(len(b) for b in batches[i:])
                break
            await ask(batch)
            await self._progress_hook(50 + 23 * (i + 1) // max(1, len(batches)), "capability_fit")
        return rows

    async def _validated_fits(
        self,
        run: AnalysisRun,
        fit_rows: list[FitRowOut],
        requirements: list[dict[str, Any]],
        key_by_ref: dict[str, str],
    ) -> list[dict[str, Any]]:
        """One row per requirement. A capability is accepted only when it is approved and the
        row cites catalogue evidence of that capability; otherwise it needs confirmation."""
        async with self.sm() as session:
            approved = dict(
                (
                    await session.execute(
                        select(Capability.key, Capability.id).where(
                            Capability.workspace_id == run.workspace_id,
                            Capability.status == CapabilityStatus.APPROVED,
                        )
                    )
                ).all()
            )
        by_code = {row.requirement_code: row for row in fit_rows}
        out = []
        for req in requirements:
            row = by_code.get(req["code"])
            if row is None:
                out.append(
                    {
                        "requirement_code": req["code"],
                        "capability_id": None,
                        "capability_key": None,
                        "capability_name": None,
                        "match_type": "not_currently_supported",
                        "confidence": "low",
                        "explanation": "No fit assessment was produced; requires confirmation.",
                        "gaps": None,
                        "evidence_ids": [],
                        "needs_confirmation": True,
                    }
                )
                continue
            key = row.capability_key
            supported = (
                key is not None
                and key in approved
                and any(key_by_ref.get(ref) == key for ref in row.evidence_ids)
            )
            needs = row.needs_confirmation or not supported
            if key is not None and not supported:
                self.stats["downgraded"] += 1
            out.append(
                {
                    "requirement_code": req["code"],
                    "capability_id": approved.get(key) if supported and key else None,
                    "capability_key": key if supported else None,
                    "capability_name": None,
                    "match_type": row.match_type.value,
                    "confidence": row.confidence if supported else "low",
                    "explanation": row.explanation,
                    "gaps": row.gaps,
                    "evidence_ids": row.evidence_ids,
                    "needs_confirmation": needs,
                }
            )
        # Names come from the database, never from model output.
        async with self.sm() as session:
            ids = [f["capability_id"] for f in out if f["capability_id"]]
            if ids:
                rows = await session.execute(
                    select(Capability.id, Capability.name).where(
                        Capability.workspace_id == run.workspace_id, Capability.id.in_(ids)
                    )
                )
                id_names = dict(rows.all())
                for f in out:
                    if f["capability_id"]:
                        f["capability_name"] = id_names.get(f["capability_id"])
        return out

    async def _progress_hook(self, percent: int, stage: str) -> None:
        if self._progress is not None:
            await self._progress(percent, stage)


async def mark_run(
    sm: async_sessionmaker[AsyncSession],
    workspace_id: uuid.UUID,
    run_id: uuid.UUID,
    status: AnalysisRunStatus,
    code: str | None = None,
) -> None:
    """Records a failed or re-queued attempt (terminal runs are never changed)."""
    async with sm() as session:
        run = await session.scalar(
            select(AnalysisRun)
            .where(AnalysisRun.workspace_id == workspace_id, AnalysisRun.id == run_id)
            .with_for_update()
        )
        if run is None or status not in RUN_ALLOWED[run.status]:
            return
        transition_run(run, status)
        run.safe_error_code = code
        if status == AnalysisRunStatus.FAILED:
            prospect = await session.scalar(
                select(Prospect).where(
                    Prospect.workspace_id == workspace_id, Prospect.id == run.prospect_id
                )
            )
            if prospect and prospect.status == ProspectStatus.IN_ANALYSIS:
                prospect.status = ProspectStatus.QUALIFIED
            audit.record(
                session,
                workspace_id=workspace_id,
                prospect_id=run.prospect_id,
                action="analysis_run.failed",
                entity_type="analysis_run",
                entity_id=run.id,
                details={"code": code},
            )
        await session.commit()


async def is_last_attempt(sm: async_sessionmaker[AsyncSession], job_id: uuid.UUID) -> bool:
    from app.models.jobs import Job

    async with sm() as session:
        row = (
            await session.execute(select(Job.retry_count, Job.max_retries).where(Job.id == job_id))
        ).first()
    return row is None or row.retry_count >= row.max_retries
