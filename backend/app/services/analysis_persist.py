"""Writes the results of one analysis run in a single transaction and builds its summary."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.contracts import AnalysisSummary, Claim, EvidenceRef, FitRow
from app.models.analysis import (
    AnalysisRun,
    AnalysisRunStatus,
    CapabilityFit,
    Evidence,
    Requirement,
    RequirementEvidence,
    RequirementPriority,
)
from app.models.prospects import Prospect, ProspectStatus
from app.services import audit
from app.services.analysis_stages import ProfileOut, SolutionOut, cited_ids

log = structlog.get_logger("analysis")


async def persist_run(
    sm: async_sessionmaker[AsyncSession],
    provider_name: str,
    stats: dict[str, int],
    transition: Callable[[AnalysisRun, AnalysisRunStatus], None],
    run: AnalysisRun,
    prospect: Prospect,
    profile: ProfileOut,
    requirements: list[dict[str, Any]],
    fits: list[dict[str, Any]],
    solution: SolutionOut,
    evidence_rows: dict[str, Evidence],
) -> dict[str, Any]:
    used_refs = (
        cited_ids(profile.model_dump())
        | cited_ids(requirements)
        | cited_ids(fits)
        | cited_ids(solution.model_dump())
    )
    now = datetime.now(UTC)
    req_models: list[Requirement] = []
    code_to_id: dict[str, uuid.UUID] = {}
    for i, r in enumerate(requirements):
        rid = uuid.uuid4()
        code_to_id[r["code"]] = rid
        model = Requirement(
            id=rid,
            workspace_id=run.workspace_id,
            prospect_id=run.prospect_id,
            analysis_run_id=run.id,
            code=r["code"],
            description=r["description"],
            category=r["category"],
            priority=RequirementPriority(r["priority"]),
            desired_outcome=r["desired_outcome"],
            acceptance_criteria=r["acceptance_criteria"],
            open_question=r["open_question"],
            confidence=r["confidence"],
            is_inferred=r["is_inferred"],
            # Keyset lists are newest-first: earlier codes get later timestamps so the
            # register lists in code order.
            created_at=now - timedelta(microseconds=i),
        )
        model.evidence_links = [
            RequirementEvidence(
                workspace_id=run.workspace_id,
                requirement_id=rid,
                evidence_id=uuid.UUID(ref),
                position=pos,
            )
            for pos, ref in enumerate(r["evidence_ids"])
        ]
        req_models.append(model)

    def claims(items: list[Any]) -> tuple[Claim, ...]:
        return tuple(
            Claim(
                text=c.text,
                basis=c.basis,
                evidence=tuple(
                    EvidenceRef(evidence_id=uuid.UUID(i), label=evidence_rows[i].label)
                    for i in c.evidence_ids
                ),
            )
            for c in items
        )

    code_desc = {r["code"]: r["description"] for r in requirements}
    assumptions = list(solution.assumptions)
    assumptions += [
        c.text
        for c in [
            *profile.company_summary,
            *solution.executive_summary,
            *solution.solution_overview,
        ]
        if c.basis == "assumption"
    ]
    open_questions = list(
        dict.fromkeys(
            [
                *profile.missing_information,
                *solution.open_questions,
                *[r["open_question"] for r in requirements if r["open_question"]],
            ]
        )
    )[:25]
    summary = AnalysisSummary(
        analysis_run_id=run.id,
        prospect_name=prospect.company_name,
        executive_summary=claims(solution.executive_summary),
        understanding=claims(profile.company_summary),
        pain_points=claims(profile.pain_points),
        objectives=claims(profile.objectives),
        success_metrics=tuple(solution.success_metrics),
        solution_overview=claims(solution.solution_overview),
        fit_matrix=tuple(
            FitRow(
                requirement=f"{f['requirement_code']}: {code_desc[f['requirement_code']]}"[:300],
                capability=f["capability_name"],
                match_type=f["match_type"],
                confidence=f["confidence"],
                note=(f["gaps"] or f["explanation"])[:500],
                needs_confirmation=f["needs_confirmation"],
            )
            for f in fits
        ),
        architecture_components=tuple(solution.architecture_components),
        integrations=tuple(solution.integrations),
        in_scope=tuple(solution.in_scope),
        out_of_scope=tuple(solution.out_of_scope),
        deliverables=tuple(solution.deliverables),
        risks=tuple(solution.risks),
        assumptions=tuple(dict.fromkeys(assumptions)),
        dependencies=tuple(solution.dependencies),
        open_questions=tuple(open_questions),
        references=tuple(
            EvidenceRef(evidence_id=uuid.UUID(ref), label=evidence_rows[ref].label)
            for ref in evidence_rows
            if ref in used_refs
        ),
    )

    async with sm() as session:
        db_run = await session.scalar(
            select(AnalysisRun)
            .where(AnalysisRun.workspace_id == run.workspace_id, AnalysisRun.id == run.id)
            .with_for_update()
        )
        if db_run is None or db_run.status != AnalysisRunStatus.RUNNING:
            return {"analysis_run_id": str(run.id), "status": "superseded"}
        session.add_all(evidence_rows.values())
        await session.flush()
        session.add_all(req_models)
        await session.flush()
        session.add_all(
            CapabilityFit(
                workspace_id=run.workspace_id,
                analysis_run_id=run.id,
                requirement_id=code_to_id[f["requirement_code"]],
                capability_id=f["capability_id"],
                capability_name=f["capability_name"],
                match_type=f["match_type"],
                confidence=f["confidence"],
                explanation=f["explanation"],
                gaps=f["gaps"],
                needs_confirmation=f["needs_confirmation"],
                evidence_ids=f["evidence_ids"],
            )
            for f in fits
        )
        db_run.profile = profile.model_dump(mode="json")
        db_run.summary = summary.model_dump(mode="json")
        db_run.input_tokens = run.input_tokens
        db_run.output_tokens = run.output_tokens
        db_run.stats = {
            **stats,
            "evidence": len(evidence_rows),
            "requirements": len(requirements),
            "fits_with_capability": sum(1 for f in fits if f["capability_id"]),
        }
        transition(db_run, AnalysisRunStatus.SUCCEEDED)
        db_prospect = await session.scalar(
            select(Prospect).where(
                Prospect.workspace_id == run.workspace_id, Prospect.id == run.prospect_id
            )
        )
        if db_prospect and db_prospect.status in (
            ProspectStatus.IN_ANALYSIS,
            ProspectStatus.NEW,
            ProspectStatus.QUALIFIED,
        ):
            db_prospect.status = ProspectStatus.ANALYSIS_READY
        audit.record(
            session,
            workspace_id=run.workspace_id,
            prospect_id=run.prospect_id,
            action="analysis_run.succeeded",
            entity_type="analysis_run",
            entity_id=run.id,
            details={"requirements": len(requirements), "provider": provider_name},
        )
        await session.commit()
    log.info("analysis_succeeded", requirements=len(requirements), **stats)
    return {
        "analysis_run_id": str(run.id),
        "requirements": len(requirements),
        "evidence": len(evidence_rows),
        "provider": provider_name,
    }
