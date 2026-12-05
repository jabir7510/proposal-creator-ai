"""Read side of estimation for other modules. Owner: estimation track."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.contracts import EstimateResult
from app.repositories import estimation as repo


async def latest_estimate(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> EstimateResult | None:
    """The current estimate for the prospect (latest calculated version), or None.

    The current version's result is recalculated on every edit, so it always matches its WBS.
    """
    result = await repo.current_result(session, workspace_id, prospect_id)
    return None if result is None else EstimateResult.model_validate(result)
