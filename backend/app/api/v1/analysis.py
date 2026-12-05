import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response

from app.api.deps import ExpectedVersion, LimiterDep, SessionDep, etag, require
from app.core.errors import NotFoundError
from app.core.permissions import Permission
from app.core.principal import Principal
from app.domain.contracts import AnalysisSummary
from app.models.analysis import AnalysisRun, Requirement
from app.repositories.pagination import split_page
from app.schemas.analysis import (
    AnalysisLatest,
    AnalysisRunOut,
    EvidenceLink,
    EvidenceOut,
    FitOut,
    RequirementOut,
    RequirementUpdate,
)
from app.schemas.common import Page
from app.schemas.jobs import JobAccepted
from app.services import analysis as service
from app.services import prospects as prospect_service
from app.services.analysis_stages import looks_like_injection
from app.services.idempotency import run_idempotent
from app.services.rate_limit import enforce

router = APIRouter(tags=["analysis"])
Reader = Annotated[Principal, Depends(require(Permission.PROSPECT_READ))]
Runner = Annotated[Principal, Depends(require(Permission.ANALYSIS_RUN))]


def _run_out(run: AnalysisRun) -> AnalysisRunOut:
    return AnalysisRunOut.model_validate(
        {
            **{c: getattr(run, c) for c in AnalysisRunOut.model_fields if c != "is_fake"},
            "is_fake": run.provider == "fake",
        }
    )


def _requirement_out(r: Requirement) -> RequirementOut:
    return RequirementOut.model_validate(
        {
            **{c: getattr(r, c) for c in RequirementOut.model_fields if c != "evidence"},
            "evidence": [
                EvidenceLink(evidence_id=link.evidence_id, label=link.evidence.label)
                for link in r.evidence_links
            ],
        }
    )


@router.post("/prospects/{prospect_id}/analysis-runs", response_model=JobAccepted, status_code=202)
async def start_analysis(
    prospect_id: uuid.UUID,
    principal: Runner,
    session: SessionDep,
    limiter: LimiterDep,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> JobAccepted:
    await enforce(limiter, f"jobs:analysis:{principal.user_id}", limit=30, window_seconds=3600)
    return await run_idempotent(
        session,
        principal,
        scope=f"analysis-run:create:{prospect_id}",
        key=idempotency_key,
        body={"prospect_id": str(prospect_id)},
        response_model=JobAccepted,
        action=lambda: service.start_run(session, principal, prospect_id),
    )


@router.get("/prospects/{prospect_id}/analysis/latest", response_model=AnalysisLatest)
async def latest_analysis(
    prospect_id: uuid.UUID, principal: Reader, session: SessionDep
) -> AnalysisLatest:
    await prospect_service.get_or_404(session, principal, prospect_id)
    latest, result = await service.latest_runs(session, principal.workspace_id, prospect_id)
    if latest is None:
        raise NotFoundError("No analysis has been run for this lead", code="no_analysis")
    fits = await service.fits_for_run(session, principal.workspace_id, result.id) if result else []
    return AnalysisLatest(
        run=_run_out(latest),
        result_run_id=result.id if result else None,
        profile=result.profile if result else None,
        summary=AnalysisSummary.model_validate(result.summary) if result else None,
        fit=[
            FitOut.model_validate(
                {
                    **{c: getattr(f, c) for c in FitOut.model_fields if c != "requirement_code"},
                    "requirement_code": code,
                }
            )
            for f, code in fits
        ],
    )


@router.get("/prospects/{prospect_id}/requirements", response_model=Page[RequirementOut])
async def list_requirements(
    prospect_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    analysis_run_id: uuid.UUID | None = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[RequirementOut]:
    """Requirements of the latest succeeded run (or of `analysis_run_id`), in code order."""
    await prospect_service.get_or_404(session, principal, prospect_id)
    if analysis_run_id is None:
        _, result = await service.latest_runs(session, principal.workspace_id, prospect_id)
        if result is None:
            return Page(items=[], next_cursor=None)
        run_id = result.id
    else:
        run_id = analysis_run_id
    stmt = service.requirements_stmt(principal.workspace_id, run_id, cursor, limit)
    stmt = stmt.where(Requirement.prospect_id == prospect_id)
    rows = list((await session.scalars(stmt)).all())
    items, next_cursor = split_page(rows, limit)
    return Page(items=[_requirement_out(r) for r in items], next_cursor=next_cursor)


@router.patch("/requirements/{requirement_id}", response_model=RequirementOut)
async def update_requirement(
    requirement_id: uuid.UUID,
    body: RequirementUpdate,
    version: ExpectedVersion,
    principal: Runner,
    session: SessionDep,
    response: Response,
) -> RequirementOut:
    requirement = await service.update_requirement(
        session, principal, requirement_id, version, body
    )
    response.headers["ETag"] = etag(requirement.version)
    return _requirement_out(requirement)


@router.get("/evidence/{evidence_id}", response_model=EvidenceOut)
async def get_evidence(
    evidence_id: uuid.UUID, principal: Reader, session: SessionDep
) -> EvidenceOut:
    evidence = await service.get_evidence_or_404(session, principal, evidence_id)
    return EvidenceOut.model_validate(
        {
            **{c: getattr(evidence, c) for c in EvidenceOut.model_fields if c != "flagged"},
            "flagged": "[flagged" in evidence.label or looks_like_injection(evidence.quote),
        }
    )
