"""End to end through real SMTP into the local Mailpit capture server (shared: only messages with
this test's unique subject are read or deleted)."""

import hashlib
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.permissions import Role
from app.models.proposals import EmailDelivery, EmailDeliveryStatus
from app.providers.email import SmtpEmailProvider
from app.workers import tasks_email
from tests.approval_fixtures import *  # noqa: F403
from tests.approval_fixtures import Team, draft, send

MAILPIT = "http://localhost:18025/api/v1"


@pytest.fixture
async def mailpit() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=MAILPIT, timeout=5) as api:
        try:
            await api.get("/info")
        except httpx.HTTPError:
            pytest.skip("Mailpit is not running (make up)")
        yield api


@pytest.mark.usefixtures("send_enabled")
async def test_send_through_mailpit(
    client: AsyncClient,
    session: AsyncSession,
    team: Team,
    mailpit: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "smtp_host", "localhost")
    monkeypatch.setattr(settings, "smtp_port", 11025)
    monkeypatch.setattr(settings, "smtp_use_tls", False)
    monkeypatch.setattr(settings, "smtp_username", "")  # Mailpit needs no credentials
    monkeypatch.setattr(tasks_email, "get_email_provider", lambda: SmtpEmailProvider(settings))
    subject = f"T5 Mailpit check {uuid.uuid4().hex}"
    query = {"query": f'subject:"{subject}"'}

    sales, approver = team.headers[Role.SALES], team.headers[Role.APPROVER]
    assert (await draft(client, sales, team.pid, subject=subject)).status_code == 200
    assert (
        await client.post(f"/api/v1/proposals/{team.pid}/submit", json={}, headers=sales)
    ).is_success
    assert (
        await client.post(f"/api/v1/proposals/{team.pid}/approve", json={}, headers=approver)
    ).is_success
    view = (await client.get(f"/api/v1/proposals/{team.pid}/approval", headers=sales)).json()
    delivery_id = view["email"]["id"]
    accepted = await send(client, team, delivery_id)
    assert accepted.status_code == 202, accepted.text
    try:
        assert (
            await tasks_email.attempt(uuid.UUID(accepted.json()["job_id"]), uuid.UUID(delivery_id))
            is None
        )
        delivery = await session.get_one(
            EmailDelivery, uuid.UUID(delivery_id), populate_existing=True
        )
        assert delivery.status == EmailDeliveryStatus.SENT

        found = (await mailpit.get("/search", params=query)).json()["messages"]
        assert len(found) == 1
        message = (await mailpit.get(f"/message/{found[0]['ID']}")).json()
        assert [a["Address"] for a in message["To"]] == ["claims.lead@example.com"]
        assert message["MessageID"] == f"proposal-delivery-{delivery_id}@example.test"
        [attachment] = message["Attachments"]
        assert attachment["ContentType"] == "application/pdf"
        part = await mailpit.get(f"/message/{found[0]['ID']}/part/{attachment['PartID']}")
        assert hashlib.sha256(part.content).hexdigest() == team.proposal.pdf_sha256
        assert "Please find our demonstration proposal attached." in message["Text"]
    finally:
        await mailpit.delete("/search", params=query)
