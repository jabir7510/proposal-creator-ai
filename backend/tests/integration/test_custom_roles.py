"""Custom dashboard roles and Super Admin authorization tests."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from tests.approval_fixtures import draft
from tests.approval_support import create_proposal
from tests.integration.conftest import PASSWORD, MakeMember, MakeWorkspace, Role, login


async def test_custom_role_crud_and_user_assignment(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    ws = await make_workspace()
    admin = await make_member(ws, Role.ADMIN)
    headers = await login(client, admin)

    # Reserved names are rejected.
    for bad_name in ("super_admin", "Super Admin", "  "):
        r = await client.post(
            "/api/v1/admin/roles",
            json={"name": bad_name, "permissions": ["prospect:read"]},
            headers=headers,
        )
        assert r.status_code in (400, 422)

    # Create a custom role.
    created = await client.post(
        "/api/v1/admin/roles",
        json={
            "name": "Deal Desk",
            "description": "Reads leads and manages rate cards",
            "permissions": ["prospect:read", "rate_card:manage"],
        },
        headers=headers,
    )
    assert created.status_code == 201
    role_id = created.json()["id"]
    assert created.json()["permissions"] == ["prospect:read", "rate_card:manage"]

    # Duplicate name -> 409.
    dup = await client.post(
        "/api/v1/admin/roles",
        json={"name": "Deal Desk", "permissions": ["prospect:read"]},
        headers=headers,
    )
    assert dup.status_code == 409

    # Create a user assigned to the custom role.
    user_resp = await client.post(
        "/api/v1/admin/users",
        json={
            "email": "dealdesk@example.com",
            "full_name": "Dana Deal",
            "is_super_admin": False,
            "custom_role_id": role_id,
            "password": PASSWORD,
        },
        headers=headers,
    )
    assert user_resp.status_code == 201
    user_id = user_resp.json()["user_id"]
    assert user_resp.json()["role_name"] == "Deal Desk"
    assert user_resp.json()["is_super_admin"] is False

    # Cannot delete a role while assigned to a user.
    delete_busy = await client.delete(f"/api/v1/admin/roles/{role_id}", headers=headers)
    assert delete_busy.status_code == 409
    assert delete_busy.json()["error"]["code"] == "role_in_use"

    # Log in as the custom-role user and verify permissions.
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "dealdesk@example.com", "password": PASSWORD},
    )
    assert login_resp.status_code == 200
    me = login_resp.json()["me"]
    assert me["role"] == "Deal Desk"
    assert me["is_super_admin"] is False
    assert me["permissions"] == ["prospect:read", "rate_card:manage"]
    custom_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    # Permitted: read leads; forbidden: create lead or manage roles.
    assert (await client.get("/api/v1/prospects", headers=custom_headers)).status_code == 200
    assert (
        await client.post(
            "/api/v1/prospects", json={"company_name": "Acme"}, headers=custom_headers
        )
    ).status_code == 403
    assert (await client.get("/api/v1/admin/roles", headers=custom_headers)).status_code == 403

    # Update the role to grant prospect:write -> takes effect immediately.
    updated = await client.patch(
        f"/api/v1/admin/roles/{role_id}",
        json={"permissions": ["prospect:read", "prospect:write"]},
        headers=headers,
    )
    assert updated.status_code == 200
    assert (
        await client.post(
            "/api/v1/prospects", json={"company_name": "Acme"}, headers=custom_headers
        )
    ).status_code == 201

    # Promote user to Super Admin, then delete the custom role.
    promote = await client.patch(
        f"/api/v1/admin/users/{user_id}",
        json={"is_super_admin": True, "custom_role_id": None},
        headers=headers,
    )
    assert promote.status_code == 204
    delete_ok = await client.delete(f"/api/v1/admin/roles/{role_id}", headers=headers)
    assert delete_ok.status_code == 204


async def test_custom_role_still_enforces_second_person_approval(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "approval_requires_second_person", True)
    ws = await make_workspace()
    admin = await make_member(ws, Role.ADMIN)
    admin_headers = await login(client, admin)

    role_resp = await client.post(
        "/api/v1/admin/roles",
        json={
            "name": "Full Operator",
            "permissions": [
                "prospect:read",
                "proposal:read",
                "proposal:edit",
                "proposal:submit",
                "proposal:approve",
            ],
        },
        headers=admin_headers,
    )
    assert role_resp.status_code == 201
    user_resp = await client.post(
        "/api/v1/admin/users",
        json={
            "email": "operator@example.com",
            "full_name": "Op User",
            "is_super_admin": False,
            "custom_role_id": role_resp.json()["id"],
            "password": PASSWORD,
        },
        headers=admin_headers,
    )
    assert user_resp.status_code == 201
    login_resp = await client.post(
        "/api/v1/auth/login", json={"email": "operator@example.com", "password": PASSWORD}
    )
    op_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    seeded = await create_proposal(session, ws, owner_id=admin.user_id)
    await draft(client, op_headers, seeded.proposal_id)
    assert (
        await client.post(
            f"/api/v1/proposals/{seeded.proposal_id}/submit", json={}, headers=op_headers
        )
    ).status_code == 200
    r = await client.post(
        f"/api/v1/proposals/{seeded.proposal_id}/approve", json={}, headers=op_headers
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "self_approval_forbidden"
