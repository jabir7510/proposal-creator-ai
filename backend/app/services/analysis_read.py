"""Read side of analysis for other modules. Owner: RAG/analysis track (replace the bodies)."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.contracts import AnalysisSummary, RequirementRef


async def latest_requirements(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> tuple[uuid.UUID | None, list[RequirementRef]]:
    """(analysis_run_id, requirements) of the latest succeeded analysis run; (None, []) if none."""
    return None, []


async def latest_analysis_summary(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> AnalysisSummary | None:
    """Summary of the latest succeeded analysis run, or None."""
    return None
