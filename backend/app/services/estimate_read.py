"""Read side of estimation for other modules. Owner: estimation track (replace the body)."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.contracts import EstimateResult


async def latest_estimate(
    session: AsyncSession, workspace_id: uuid.UUID, prospect_id: uuid.UUID
) -> EstimateResult | None:
    """The current estimate for the prospect (latest calculated version), or None."""
    return None
