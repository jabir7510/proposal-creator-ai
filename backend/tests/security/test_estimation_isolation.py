"""Estimation endpoints: another workspace sees exactly a missing resource."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import Role
from app.services import estimate_read
from tests.integration.conftest import MakeMember, MakeWorkspace, login
from tests.integration.test_estimation import drafted, setup_ws

pytestmark = pytest.mark.usefixtures("database")
API = "/api/v1"


async def test_other_workspace_cannot_read_or_change_estimates(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    owner = await setup_ws(client, session, make_workspace, make_member)
    est, etag = await drafted(client, session, owner)
    other = await setup_ws(client, session, make_workspace, make_member)  # has its own catalogue
    h = await login(client, await make_member(other.ws, Role.SUPER_ADMIN))
    pid, eid = owner.prospect_id, est["id"]
    tid = est["tasks"][0]["id"]
    w = {**h, "If-Match": etag}
    base = f"{API}/prospects/{pid}/estimates"
    responses = [
        await client.get(f"{base}/current", headers=h),
        await client.get(f"{base}/{eid}", headers=h),
        await client.post(f"{base}/draft", headers=h),
        await client.patch(f"{base}/{eid}/tasks/{tid}", json={"name": "x"}, headers=w),
        await client.delete(f"{base}/{eid}/tasks/{tid}", headers=w),
        await client.patch(f"{base}/{eid}", json={"assumptions": ["x"]}, headers=w),
        await client.post(f"{base}/{eid}/recalculate", headers=w),
        await client.post(
            f"{base}/{eid}/discounts",
            json={"description": "x", "kind": "amount", "value": "1"},
            headers=w,
        ),
        # The other workspace's own prospect cannot reach this estimate either.
        await client.get(f"{API}/prospects/{other.prospect_id}/estimates/{eid}", headers=h),
    ]
    assert [r.status_code for r in responses] == [404] * len(responses)
    assert (await client.get(base, headers=h)).json()["items"] == []
    cards = (await client.get(f"{API}/admin/rate-cards", headers=owner.h_admin)).json()["items"]
    foreign = await client.get(f"{API}/admin/rate-cards/{cards[0]['id']}", headers=h)
    assert foreign.status_code == 404
    retire = await client.post(
        f"{API}/admin/rate-cards/{cards[0]['id']}/retire", headers={**h, "If-Match": 'W/"1"'}
    )
    assert retire.status_code == 404
    assert await estimate_read.latest_estimate(session, other.ws, uuid.UUID(pid)) is None
    unchanged = await client.get(f"{base}/current", headers=owner.h_sales)
    assert unchanged.headers["ETag"] == etag
