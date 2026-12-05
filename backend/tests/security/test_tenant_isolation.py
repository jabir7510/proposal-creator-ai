"""Cross-workspace access must behave exactly like a missing resource."""

import pytest
from httpx import AsyncClient

from app.core.permissions import Role
from tests.integration.conftest import MakeMember, MakeWorkspace, login

pytestmark = pytest.mark.usefixtures("database")

LEAD = {
    "company_name": "Acme Mutual",
    "contacts": [{"name": "Ann", "email": "ann@acme.example.com"}],
}


async def test_other_workspace_cannot_read_or_change(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    owner = await make_member(await make_workspace(), Role.STAFF)
    outsider = await make_member(await make_workspace(), Role.SUPER_ADMIN)
    h_owner, h_out = await login(client, owner), await login(client, outsider)

    created = await client.post("/api/v1/prospects", json=LEAD, headers=h_owner)
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    contact_id = created.json()["contacts"][0]["id"]

    assert (await client.get(f"/api/v1/prospects/{pid}", headers=h_out)).status_code == 404
    patch = await client.patch(
        f"/api/v1/prospects/{pid}", json={"industry": "x"}, headers={**h_out, "If-Match": '"1"'}
    )
    assert patch.status_code == 404
    contact = await client.patch(
        f"/api/v1/prospects/{pid}/contacts/{contact_id}", json={"name": "x"}, headers=h_out
    )
    assert contact.status_code == 404
    listing = await client.get("/api/v1/prospects", headers=h_out)
    assert listing.json()["items"] == []
    summary = await client.get("/api/v1/dashboard/summary", headers=h_out)
    assert summary.json()["total_prospects"] == 0
    audit = await client.get("/api/v1/audit-events", headers=h_out)
    assert all(e["prospect_id"] != pid for e in audit.json()["items"])


async def test_workspace_in_body_is_ignored(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    member = await make_member(await make_workspace(), Role.STAFF)
    other_ws = await make_workspace()
    headers = await login(client, member)
    response = await client.post(
        "/api/v1/prospects", json={**LEAD, "workspace_id": str(other_ws)}, headers=headers
    )
    assert response.status_code == 422  # unknown fields are rejected outright
