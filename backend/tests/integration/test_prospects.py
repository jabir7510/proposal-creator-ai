import pytest
from httpx import AsyncClient

from tests.integration.conftest import MakeMember, MakeWorkspace, QueryCounter, Role, login

LEAD = {
    "company_name": "  Gulf Takaful  Co ",
    "website": "GulfTakaful.example",
    "industry": "Takaful",
    "consent_status": "granted",
    "contacts": [
        {"name": "Sara", "email": "Sara@GulfTakaful.example"},
        {"name": "Omar", "email": "omar@gulftakaful.example", "is_primary": True},
    ],
}


@pytest.mark.parametrize(
    ("role", "can_write"),
    [(Role.ADMIN, True), (Role.SALES, True), (Role.APPROVER, False), (Role.REVIEWER, False)],
)
async def test_rbac_matrix(
    client: AsyncClient,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
    role: Role,
    can_write: bool,
) -> None:
    ws = await make_workspace()
    sales = await make_member(ws, Role.SALES)
    member = await make_member(ws, role)
    seed = await client.post("/api/v1/prospects", json=LEAD, headers=await login(client, sales))
    headers = await login(client, member)
    create = await client.post("/api/v1/prospects", json=LEAD, headers=headers)
    assert (create.status_code == 201) is can_write
    assert create.status_code in (201, 403)
    read = await client.get(f"/api/v1/prospects/{seed.json()['id']}", headers=headers)
    assert read.status_code == 200
    admin_only = await client.get("/api/v1/admin/users", headers=headers)
    assert (admin_only.status_code == 200) is (role == Role.ADMIN)


async def test_create_normalises_and_edit_uses_versions(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    headers = await login(client, await make_member(await make_workspace(), Role.SALES))
    created = await client.post("/api/v1/prospects", json=LEAD, headers=headers)
    body = created.json()
    assert body["company_name"] == "Gulf Takaful Co"
    assert body["website"] == "https://gulftakaful.example/"
    assert body["consent_recorded_at"] is not None
    assert [c["is_primary"] for c in body["contacts"]] == [False, True]
    assert body["contacts"][0]["email"] == "sara@gulftakaful.example"
    pid = body["id"]

    no_version = await client.patch(
        f"/api/v1/prospects/{pid}", json={"region": "UAE"}, headers=headers
    )
    assert no_version.status_code == 428
    ok = await client.patch(
        f"/api/v1/prospects/{pid}",
        json={"region": "UAE"},
        headers={**headers, "If-Match": created.headers["ETag"]},
    )
    assert ok.status_code == 200 and ok.json()["version"] == 2
    stale = await client.patch(
        f"/api/v1/prospects/{pid}",
        json={"region": "KSA"},
        headers={**headers, "If-Match": created.headers["ETag"]},
    )
    assert stale.status_code == 412
    workflow_status = await client.patch(
        f"/api/v1/prospects/{pid}",
        json={"status": "proposal_sent"},
        headers={**headers, "If-Match": ok.headers["ETag"]},
    )
    assert workflow_status.status_code == 400


@pytest.mark.parametrize(
    "website",
    [
        "ftp://x.example",
        "http://127.0.0.1",
        "http://user:pw@x.example",
        "http://x.example:8080",
        "localhost",
    ],
)
async def test_unsafe_websites_rejected(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember, website: str
) -> None:
    headers = await login(client, await make_member(await make_workspace(), Role.SALES))
    response = await client.post(
        "/api/v1/prospects", json={**LEAD, "website": website}, headers=headers
    )
    assert response.status_code == 422
    assert website not in response.text  # submitted values are not echoed


async def test_list_pagination_and_query_counts(
    client: AsyncClient,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
    query_counter: QueryCounter,
) -> None:
    headers = await login(client, await make_member(await make_workspace(), Role.SALES))
    for i in range(7):
        await client.post(
            "/api/v1/prospects", json={**LEAD, "company_name": f"Lead {i}"}, headers=headers
        )

    query_counter.count = 0
    first = await client.get("/api/v1/prospects?limit=5", headers=headers)
    list_queries = query_counter.count
    second = await client.get(
        f"/api/v1/prospects?limit=5&cursor={first.json()['next_cursor']}", headers=headers
    )
    names = [p["company_name"] for p in first.json()["items"] + second.json()["items"]]
    assert len(names) == len(set(names)) == 7
    assert second.json()["next_cursor"] is None
    assert list_queries <= 3  # auth lookup + page; no per-row queries

    query_counter.count = 0
    await client.get("/api/v1/dashboard/summary", headers=headers)
    assert query_counter.count <= 4
    search = await client.get("/api/v1/prospects?q=%25", headers=headers)
    assert search.json()["items"] == []  # LIKE wildcards are escaped


async def test_contacts_and_audit_trail(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    ws = await make_workspace()
    headers = await login(client, await make_member(ws, Role.SALES))
    pid = (await client.post("/api/v1/prospects", json=LEAD, headers=headers)).json()["id"]
    dup = await client.post(
        f"/api/v1/prospects/{pid}/contacts",
        json={"name": "Dup", "email": "SARA@gulftakaful.example"},
        headers=headers,
    )
    assert dup.status_code == 409
    new = await client.post(
        f"/api/v1/prospects/{pid}/contacts",
        json={"name": "Lina", "email": "lina@x.example", "is_primary": True},
        headers=headers,
    )
    assert new.status_code == 201
    detail = (await client.get(f"/api/v1/prospects/{pid}", headers=headers)).json()
    assert [c["name"] for c in detail["contacts"] if c["is_primary"]] == ["Lina"]

    admin = await login(client, await make_member(ws, Role.ADMIN))
    events = (await client.get(f"/api/v1/audit-events?prospect_id={pid}", headers=admin)).json()[
        "items"
    ]
    actions = {e["action"] for e in events}
    # Finding 3: every audit row identifies its entity.
    assert all(e["entity_id"] for e in events)
    contact_events = [e for e in events if e["action"] == "contact.created"]
    assert contact_events[0]["entity_id"] == new.json()["id"]
    assert {"prospect.created", "contact.created", "prospect.viewed"} <= actions
    assert all("gulftakaful" not in str(e["details"]) for e in events)


async def test_admin_cannot_lock_self_out(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    admin = await make_member(await make_workspace(), Role.ADMIN)
    headers = await login(client, admin)
    role_resp = await client.post(
        "/api/v1/admin/roles",
        json={"name": "Viewer", "permissions": ["prospect:read"]},
        headers=headers,
    )
    assert role_resp.status_code == 201
    demote = await client.patch(
        f"/api/v1/admin/users/{admin.user_id}",
        json={"is_super_admin": False, "custom_role_id": role_resp.json()["id"]},
        headers=headers,
    )
    remove = await client.delete(f"/api/v1/admin/users/{admin.user_id}", headers=headers)
    assert demote.status_code == remove.status_code == 400


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/prospects?cursor=garbage",
        "/api/v1/prospects?cursor=MjAyNi0wMS0wMVQwMDowMDowMCswMDowMHxub3QtYS11dWlk",  # bad uuid
        "/api/v1/audit-events?cursor=MjAyNi0wMS0wMVQwMDowMDowMCswMDowMHx4eXo=",
    ],
)
async def test_malformed_cursor_is_400(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember, path: str
) -> None:
    headers = await login(client, await make_member(await make_workspace(), Role.ADMIN))
    response = await client.get(path, headers=headers)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_cursor"


@pytest.mark.parametrize(
    "body", [{"company_name": None}, {"status": None}, {"company_name": "   "}]
)
async def test_patch_rejects_null_or_blank_required_fields(
    client: AsyncClient,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
    body: dict[str, object],
) -> None:
    headers = await login(client, await make_member(await make_workspace(), Role.SALES))
    created = await client.post("/api/v1/prospects", json=LEAD, headers=headers)
    response = await client.patch(
        f"/api/v1/prospects/{created.json()['id']}",
        json=body,
        headers={**headers, "If-Match": created.headers["ETag"]},
    )
    assert response.status_code == 422


async def test_oversized_body_rejected(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    headers = await login(client, await make_member(await make_workspace(), Role.SALES))
    huge = {**LEAD, "problem_statement": "x" * (1024 * 1024 + 10)}
    response = await client.post("/api/v1/prospects", json=huge, headers=headers)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


async def test_contact_patch_rejects_null(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    headers = await login(client, await make_member(await make_workspace(), Role.SALES))
    body = (await client.post("/api/v1/prospects", json=LEAD, headers=headers)).json()
    url = f"/api/v1/prospects/{body['id']}/contacts/{body['contacts'][0]['id']}"
    for field in ("name", "email", "is_primary"):
        assert (await client.patch(url, json={field: None}, headers=headers)).status_code == 422
