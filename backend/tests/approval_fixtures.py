"""Fixtures for the approval/email (T5) suites: `from tests.approval_fixtures import *`."""

import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.permissions import Role
from app.providers.email import OutgoingEmail
from app.workers import tasks_email
from tests.approval_support import SeededProposal, create_proposal
from tests.integration.conftest import MakeMember, MakeWorkspace, Member, login

__all__ = [
    "FakeEmailProvider",
    "Team",
    "approve_flow",
    "draft",
    "fake_smtp",
    "send",
    "send_enabled",
    "team",
]

DRAFT = {
    "recipient_email": "claims.lead@example.com",
    "subject": "Proposal for Fictional Insurer Ltd",
    "body": "Dear Claims Lead,\n\nPlease find our demonstration proposal attached.\n\nKind regards",
}


@dataclass
class Team:
    workspace_id: uuid.UUID
    members: dict[Role, Member]
    headers: dict[Role, dict[str, str]]
    proposal: SeededProposal

    @property
    def pid(self) -> str:
        return self.proposal.proposal_id


@pytest.fixture
async def team(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> Team:
    ws = await make_workspace()
    members = {role: await make_member(ws, role) for role in Role}
    headers = {role: await login(client, m) for role, m in members.items()}
    proposal = await create_proposal(session, ws, owner_id=members[Role.STAFF].user_id)
    return Team(ws, members, headers, proposal)


@pytest.fixture
def send_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "email_send_enabled", True)


@dataclass
class FakeEmailProvider:
    """Captures messages. `connect_errors` and `send_errors` are consumed one per call."""

    sent: list[OutgoingEmail] = field(default_factory=list)
    connects: int = 0
    connect_errors: list[Exception] = field(default_factory=list)
    send_errors: list[Exception] = field(default_factory=list)

    async def connect(self) -> "FakeEmailProvider":
        self.connects += 1
        if self.connect_errors:
            raise self.connect_errors.pop(0)
        return self

    async def send(self, email: OutgoingEmail) -> str:
        self.sent.append(email)
        if self.send_errors:
            raise self.send_errors.pop(0)
        return email.message_id

    async def close(self) -> None:
        return None


@pytest.fixture
def fake_smtp(monkeypatch: pytest.MonkeyPatch) -> FakeEmailProvider:
    fake = FakeEmailProvider()
    monkeypatch.setattr(tasks_email, "get_email_provider", lambda: fake)
    return fake


async def draft(
    client: AsyncClient, headers: dict[str, str], pid: str, **overrides: Any
) -> Response:
    return await client.put(
        f"/api/v1/proposals/{pid}/email-draft", json={**DRAFT, **overrides}, headers=headers
    )


async def approve_flow(client: AsyncClient, team: Team) -> str:
    """Sales drafts and submits; the approver approves. Returns the delivery id."""
    r = await draft(client, team.headers[Role.STAFF], team.pid)
    assert r.status_code == 200, r.text
    r = await client.post(
        f"/api/v1/proposals/{team.pid}/submit", json={}, headers=team.headers[Role.STAFF]
    )
    assert r.status_code == 200, r.text
    r = await client.post(
        f"/api/v1/proposals/{team.pid}/approve",
        json={"comment": "Looks right"},
        headers=team.headers[Role.SUPER_ADMIN],
    )
    assert r.status_code == 200, r.text
    view = await client.get(
        f"/api/v1/proposals/{team.pid}/approval", headers=team.headers[Role.STAFF]
    )
    delivery_id: str = view.json()["email"]["id"]
    return delivery_id


async def send(
    client: AsyncClient, team: Team, delivery_id: str, key: str | None = "send-1"
) -> Response:
    headers = dict(team.headers[Role.SUPER_ADMIN])
    if key is not None:
        headers["Idempotency-Key"] = key
    return await client.post(
        f"/api/v1/proposals/{team.pid}/email-deliveries/{delivery_id}/send",
        json=None,
        headers=headers,
    )
