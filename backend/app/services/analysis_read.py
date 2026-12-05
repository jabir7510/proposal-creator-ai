"""Read side of analysis for other modules. Owner: RAG/analysis track."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.contracts import AnalysisSummary, RequirementRef
from app.models.analysis import (
    AnalysisRun,
    AnalysisRunStatus,
    CapabilityFit,
    Requirement,
    RequirementUserStatus,
)


def _latest_succeeded(workspace_id: uuid.UUID, prospect_id: uuid.UUID):  # type: ignore[no-untyped-def]
    return (
        select(AnalysisRun.id, AnalysisRun.summary)
        .where(
            AnalysisRun.workspace_id == workspace_id,
            AnalysisRun.prospect_id == prospect_id,
            AnalysisRun.status == AnalysisRunStatus.SUCCEEDED,
        )
        .order_by(AnalysisRun.created_at.desc(), AnalysisRun.id.desc())
        .limit(1)
    )


async def latest_requirements(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> tuple[uuid.UUID | None, list[RequirementRef]]:
    """(analysis_run_id, requirements) of the latest succeeded analysis run; (None, []) if none.

    Requirements rejected by a reviewer are excluded; user edits are included.
    """
    run_id = await session.scalar(
        _latest_succeeded(workspace_id, prospect_id).with_only_columns(AnalysisRun.id)
    )
    if run_id is None:
        return None, []
    rows = await session.execute(
        select(Requirement, CapabilityFit.match_type)
        .outerjoin(
            CapabilityFit,
            (CapabilityFit.workspace_id == Requirement.workspace_id)
            & (CapabilityFit.requirement_id == Requirement.id),
        )
        .where(
            Requirement.workspace_id == workspace_id,
            Requirement.analysis_run_id == run_id,
            Requirement.user_status != RequirementUserStatus.REJECTED,
        )
        .order_by(Requirement.code)
    )
    return run_id, [
        RequirementRef(
            requirement_id=r.id,
            code=r.code,
            description=r.description,
            category=r.category,
            priority=r.priority.value,
            confidence=r.confidence,
            is_inferred=r.is_inferred,
            match_type=match.value if match else None,
        )
        for r, match in rows.all()
    ]


async def latest_analysis_summary(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> AnalysisSummary | None:
    """Summary of the latest succeeded analysis run, or None."""
    row = (await session.execute(_latest_succeeded(workspace_id, prospect_id))).first()
    if row is None or not row.summary:
        return None
    return AnalysisSummary.model_validate(row.summary)
