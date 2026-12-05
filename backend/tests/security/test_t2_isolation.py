"""Cross-workspace and cross-prospect denial for every capability and analysis endpoint: a
foreign resource behaves exactly like a missing one."""

import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import Role
from tests.integration.conftest import MakeMember, MakeWorkspace, login
from tests.t2_support import make_prospect, seed_results

CAP = {
    "key": "secret-cap",
    "name": "Secret",
    "kind": "service",
    "category": "Service",
    "summary": "Owner workspace only.",
    "source_urls": ["https://ainsurtek.com/"],
}


async def test_other_workspace_gets_404_everywhere(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    ws_owner, ws_other = await make_workspace(), await make_workspace()
    owner = await login(client, await make_member(ws_owner, Role.SUPER_ADMIN))
    outsider = await login(client, await make_member(ws_other, Role.SUPER_ADMIN))
    prospect = await make_prospect(session, ws_owner, problem_statement="x")
    _, req, evidence = await seed_results(session, ws_owner, prospect.id)
    cap = (await client.post("/api/v1/admin/capabilities", json=CAP, headers=owner)).json()

    v1 = {"If-Match": 'W/"1"'}
    calls = [
        ("GET", "/api/v1/admin/capabilities/{}", cap["id"], None, {}),
        ("PATCH", "/api/v1/admin/capabilities/{}", cap["id"], {"name": "x"}, v1),
        ("POST", "/api/v1/admin/capabilities/{}/review", cap["id"], {"decision": "approve"}, v1),
        ("POST", "/api/v1/prospects/{}/analysis-runs", prospect.id, None, {}),
        ("GET", "/api/v1/prospects/{}/analysis/latest", prospect.id, None, {}),
        ("GET", "/api/v1/prospects/{}/requirements", prospect.id, None, {}),
        ("PATCH", "/api/v1/requirements/{}", req.id, {"user_status": "accepted"}, v1),
        ("GET", "/api/v1/evidence/{}", evidence.id, None, {}),
    ]
    for method, template, resource_id, body, extra in calls:
        headers = {**outsider, **extra}
        foreign = await client.request(
            method, template.format(resource_id), json=body, headers=headers
        )
        missing = await client.request(
            method, template.format(uuid.uuid4()), json=body, headers=headers
        )
        assert foreign.status_code == missing.status_code == 404, (method, template, foreign.text)
        assert foreign.json()["error"]["code"] == missing.json()["error"]["code"]
        assert foreign.json()["error"]["message"] == missing.json()["error"]["message"]
    listing = await client.get("/api/v1/admin/capabilities", headers=outsider)
    assert listing.json()["items"] == []
    # The owner still sees everything.
    assert (await client.get(f"/api/v1/evidence/{evidence.id}", headers=owner)).status_code == 200


async def test_requirements_of_another_prospect_are_not_listed(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    ws = await make_workspace()
    h = await login(client, await make_member(ws, Role.STAFF))
    p1 = await make_prospect(session, ws)
    p2 = await make_prospect(session, ws)
    run1, _, _ = await seed_results(session, ws, p1.id)
    # Asking for p1's run through p2's URL returns nothing.
    r = await client.get(
        f"/api/v1/prospects/{p2.id}/requirements?analysis_run_id={run1.id}", headers=h
    )
    assert r.status_code == 200 and r.json()["items"] == []
