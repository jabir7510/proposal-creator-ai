"""Phase 9 limits: per-lead AI budget and rate limits on rendering and sending."""

import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.permissions import Role
from app.models.analysis import AIUsageRecord
from tests.integration.conftest import MakeMember, MakeWorkspace, login
from tests.t2_support import make_prospect, seed_results


async def test_analysis_refused_when_lead_ai_budget_is_used(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    ws = await make_workspace()
    sales = await login(client, await make_member(ws, Role.STAFF))
    prospect = await make_prospect(session, ws)
    other = await make_prospect(session, ws)
    run, _, _ = await seed_results(session, ws, prospect.id)
    budget = get_settings().prospect_ai_token_budget
    session.add(
        AIUsageRecord(
            workspace_id=ws,
            analysis_run_id=run.id,
            task="analysis.requirements",
            prompt_version="v1",
            provider="fake",
            model="fake",
            input_tokens=budget - 10,
            output_tokens=10,
        )
    )
    await session.commit()

    r = await client.post(f"/api/v1/prospects/{prospect.id}/analysis-runs", headers=sales)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "prospect_ai_budget_exhausted"
    # The budget is per lead: another lead in the same workspace is unaffected.
    r = await client.post(f"/api/v1/prospects/{other.id}/analysis-runs", headers=sales)
    assert r.status_code == 202


async def test_render_and_send_are_rate_limited(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    ws = await make_workspace()
    sales = await login(client, await make_member(ws, Role.STAFF))
    approver = await login(client, await make_member(ws, Role.SUPER_ADMIN))

    render = f"/api/v1/proposals/{uuid.uuid4()}/generate-artifacts"
    codes = [(await client.post(render, headers=sales)).status_code for _ in range(31)]
    assert set(codes[:30]) == {404} and codes[30] == 429

    send = f"/api/v1/proposals/{uuid.uuid4()}/email-deliveries/{uuid.uuid4()}/send"
    headers = {**approver, "Idempotency-Key": "k"}
    codes = [(await client.post(send, headers=headers)).status_code for _ in range(21)]
    assert 429 not in codes[:20] and codes[20] == 429
