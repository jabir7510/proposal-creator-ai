"""Approval/email: RBAC per role, cross-workspace denial and header injection."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import Role
from tests.approval_fixtures import *  # noqa: F403
from tests.approval_fixtures import Team, approve_flow, draft
from tests.approval_support import create_proposal
from tests.integration.conftest import MakeMember, MakeWorkspace, login

Z = "00000000-0000-0000-0000-000000000000"


def _endpoints(pid: str, did: str) -> list[tuple[str, str]]:
    return [
        ("GET", f"/api/v1/proposals/{pid}/approval"),
        ("POST", f"/api/v1/proposals/{pid}/submit"),
        ("POST", f"/api/v1/proposals/{pid}/approve"),
        ("POST", f"/api/v1/proposals/{pid}/reject"),
        ("PUT", f"/api/v1/proposals/{pid}/email-draft"),
        ("GET", f"/api/v1/proposals/{pid}/email-deliveries"),
        ("GET", f"/api/v1/proposals/{pid}/email-deliveries/{did}"),
        ("POST", f"/api/v1/proposals/{pid}/email-deliveries/{did}/send"),
        ("POST", f"/api/v1/proposals/{pid}/email-deliveries/{did}/cancel"),
    ]


def _body(path: str) -> dict[str, str] | None:
    if path.endswith("email-draft"):
        return {
            "recipient_email": "x@example.com",
            "subject": "Hello",
            "body": "Body",
        }
    return {} if path.rsplit("/", 1)[-1] in ("submit", "approve", "reject") else None


@pytest.mark.usefixtures("send_enabled")
async def test_other_workspace_gets_identical_404(
    client: AsyncClient,
    session: AsyncSession,
    team: Team,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    delivery_id = await approve_flow(client, team)
    outsider = await make_member(await make_workspace(), Role.SUPER_ADMIN)
    headers = {**(await login(client, outsider)), "Idempotency-Key": "k1"}
    # The outsider's own workspace has a proposal too: IDs from it must not unlock ours.
    await create_proposal(session, outsider.workspace_id)
    for pid, did in ((team.pid, delivery_id), (Z, Z), (team.pid, Z)):
        for method, path in _endpoints(pid, did):
            r = await client.request(method, path, json=_body(path), headers=headers)
            assert r.status_code == 404, (method, path, r.text)
            assert r.json()["error"]["code"] == "not_found"
            assert r.json()["error"]["message"] in ("Proposal not found", "Email not found")


ALLOWED: dict[str, set[Role]] = {
    "approval": set(Role),
    "submit": {Role.SUPER_ADMIN, Role.STAFF},
    "approve": {Role.SUPER_ADMIN, Role.SUPER_ADMIN},
    "reject": {Role.SUPER_ADMIN, Role.SUPER_ADMIN},
    "email-draft": {Role.SUPER_ADMIN, Role.STAFF},
    "email-deliveries": set(Role),
    "delivery": set(Role),
    "send": {Role.SUPER_ADMIN, Role.SUPER_ADMIN},
    "cancel": {Role.SUPER_ADMIN, Role.STAFF, Role.SUPER_ADMIN},
}


@pytest.mark.parametrize("role", list(Role))
async def test_rbac_per_role(client: AsyncClient, team: Team, role: Role) -> None:
    did = (await draft(client, team.headers[Role.STAFF], team.pid)).json()["id"]
    headers = {**team.headers[role], "Idempotency-Key": f"k-{role.value}"}
    for method, path in _endpoints(team.pid, did):
        name = path.rsplit("/", 1)[-1]
        name = "delivery" if name == did else name
        r = await client.request(method, path, json=_body(path), headers=headers)
        if role in ALLOWED[name]:
            code = r.json().get("error", {}).get("code") if r.content else None
            assert code != "permission_denied", (role, path, r.text)
        else:
            assert r.status_code == 403, (role, path, r.text)
            assert r.json()["error"]["code"] == "permission_denied"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("subject", "Proposal\r\nBcc: victim@example.com"),
        ("subject", "Proposal\nBcc: victim@example.com"),
        ("subject", "Proposal\u2028Bcc: victim@example.com"),
        ("subject", "Proposal\x00"),
        ("recipient_email", "a@example.com\r\nBcc: victim@example.com"),
        ("recipient_email", "a@example.com, b@example.com"),
        ("recipient_email", "Victim <a@example.com>"),
        ("recipient_email", "not-an-email"),
        ("subject", ""),
        ("subject", "x" * 201),
        ("body", ""),
        ("body", "x" * 20_001),
        ("subject", None),
    ],
)
async def test_email_draft_rejects_header_injection_and_bad_input(
    client: AsyncClient, team: Team, field: str, value: str | None
) -> None:
    r = await draft(client, team.headers[Role.STAFF], team.pid, **{field: value})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "validation_error"
    assert any(
        d["field"].endswith(field) or d["field"] == "body" for d in r.json()["error"]["details"]
    )


async def test_email_draft_extra_fields_and_unicode(client: AsyncClient, team: Team) -> None:
    sales = team.headers[Role.STAFF]
    r = await draft(client, sales, team.pid, bcc="victim@example.com")
    assert r.status_code == 422
    r = await draft(
        client, sales, team.pid, subject="Proposta — Seguros Ñandú 保险", body="Olá\r\nmundo"
    )
    assert r.status_code == 200, r.text
    assert r.json()["subject"] == "Proposta — Seguros Ñandú 保险"
    assert r.json()["body"] == "Olá\nmundo"


async def test_recipient_domain_allowlist(
    client: AsyncClient, team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "email_recipient_domain_allowlist", "example.org")
    r = await draft(client, team.headers[Role.STAFF], team.pid)
    assert r.status_code == 400 and r.json()["error"]["code"] == "recipient_domain_not_allowed"
    r = await draft(client, team.headers[Role.STAFF], team.pid, recipient_email="cl@example.org")
    assert r.status_code == 200


async def test_reviewer_is_read_only(client: AsyncClient, team: Team) -> None:
    r = await client.get(f"/api/v1/proposals/{team.pid}/approval", headers=team.headers[Role.STAFF])
    assert r.status_code == 200
    assert uuid.UUID(r.json()["proposal"]["id"]) == uuid.UUID(team.pid)
