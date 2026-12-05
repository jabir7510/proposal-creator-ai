"""Cross-workspace proposal access behaves exactly like a missing proposal (identical 404)."""

import uuid

from httpx import AsyncClient

from app.core.permissions import Role
from tests.integration.conftest import MakeMember, MakeWorkspace, login

API = "/api/v1"


async def test_other_workspace_gets_identical_404(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    owner = await login(client, await make_member(await make_workspace(), Role.STAFF))
    outsider = await login(client, await make_member(await make_workspace(), Role.SUPER_ADMIN))
    lead = await client.post(f"{API}/prospects", json={"company_name": "Acme"}, headers=owner)
    pid = lead.json()["id"]
    created = await client.post(f"{API}/prospects/{pid}/proposals", json={}, headers=owner)
    prop_id, etag = created.json()["id"], created.headers["etag"]
    edit = {"risks": ["x"]}

    for target in (prop_id, str(uuid.uuid4())):  # foreign and missing look the same
        responses = [
            await client.get(f"{API}/proposals/{target}", headers=outsider),
            await client.get(f"{API}/proposals/{target}/revisions", headers=outsider),
            await client.get(f"{API}/proposals/{target}/revisions/1", headers=outsider),
            await client.get(f"{API}/proposals/{target}/artifacts", headers=outsider),
            await client.patch(
                f"{API}/proposals/{target}/draft", json=edit, headers={**outsider, "If-Match": etag}
            ),
            await client.post(f"{API}/proposals/{target}/generate-artifacts", headers=outsider),
        ]
        for r in responses:
            assert r.status_code == 404, r.request.url
            assert r.json()["error"]["code"] == "not_found"
    assert (
        await client.post(f"{API}/prospects/{pid}/proposals", json={}, headers=outsider)
    ).status_code == 404
    assert (
        await client.get(f"{API}/prospects/{pid}/proposals", headers=outsider)
    ).status_code == 404
    # The owner still sees one unchanged revision.
    mine = await client.get(f"{API}/proposals/{prop_id}/revisions", headers=owner)
    assert [r["number"] for r in mine.json()["items"]] == [1]


async def test_workspace_or_estimate_in_body_is_rejected(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    owner = await login(client, await make_member(await make_workspace(), Role.STAFF))
    lead = await client.post(f"{API}/prospects", json={"company_name": "Acme"}, headers=owner)
    pid = lead.json()["id"]
    r = await client.post(
        f"{API}/prospects/{pid}/proposals",
        json={"workspace_id": str(uuid.uuid4())},
        headers=owner,
    )
    assert r.status_code == 422
