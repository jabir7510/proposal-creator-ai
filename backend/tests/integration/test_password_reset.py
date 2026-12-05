"""Forgot-password flow: no account discovery, single-use expiring links, sessions revoked."""

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.permissions import Role
from app.db.session import get_sessionmaker
from app.models.audit import AuditEvent
from app.models.identity import PasswordResetRequest, RefreshToken, User
from app.models.jobs import OutboxEvent
from app.providers.email import EmailUnavailableError
from app.services import password_reset
from tests.approval_fixtures import FakeEmailProvider
from tests.integration.conftest import PASSWORD, MakeMember, MakeWorkspace, login

NEW_PASSWORD = "a-brand-new-passphrase-7"


async def request(client: AsyncClient, email: str) -> None:
    r = await client.post("/api/v1/auth/password-reset", json={"email": email})
    assert r.status_code == 202, r.text
    assert "If an account exists" in r.json()["message"]


async def deliver(session: AsyncSession) -> tuple[FakeEmailProvider, str]:
    reset_id = await session.scalar(
        select(PasswordResetRequest.id).order_by(PasswordResetRequest.created_at.desc())
    )
    assert reset_id is not None
    fake = FakeEmailProvider()
    outcome = await password_reset.send_reset(get_sessionmaker(), get_settings(), reset_id, fake)
    assert outcome == "sent"
    [email] = fake.sent
    match = re.search(r"/reset-password#token=([\w-]+)", email.body)
    assert match, "the email carries the reset link"
    return fake, match.group(1)


async def test_full_reset_flow_and_link_is_single_use(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    member = await make_member(await make_workspace(), Role.STAFF)
    await login(client, member)  # an existing session that must end after the reset
    await request(client, member.email)
    outbox = await session.scalar(
        select(OutboxEvent).where(OutboxEvent.task_name == password_reset.SEND_TASK)
    )
    assert outbox is not None and set(outbox.payload) == {"reset_id"}  # IDs only, no token

    fake, token = await deliver(session)
    assert fake.sent[0].recipient == member.email and fake.sent[0].attachment is None
    stored = await session.scalar(select(PasswordResetRequest.token_hash))
    assert stored and token not in stored  # only the hash is kept

    r = await client.post(
        "/api/v1/auth/password-reset/confirm", json={"token": token, "password": NEW_PASSWORD}
    )
    assert r.status_code == 200, r.text
    old = await client.post(
        "/api/v1/auth/login", json={"email": member.email, "password": PASSWORD}
    )
    assert old.status_code == 401
    new = await client.post(
        "/api/v1/auth/login", json={"email": member.email, "password": NEW_PASSWORD}
    )
    assert new.status_code == 200
    open_sessions = await session.scalar(
        select(func.count())
        .select_from(RefreshToken)
        .where(RefreshToken.user_id == member.user_id, RefreshToken.revoked_at.is_(None))
    )
    assert open_sessions == 1  # only the session created after the reset

    again = await client.post(
        "/api/v1/auth/password-reset/confirm", json={"token": token, "password": NEW_PASSWORD}
    )
    assert again.status_code == 400 and again.json()["error"]["code"] == "invalid_reset_token"
    actions = set(await session.scalars(select(AuditEvent.action)))
    assert {"auth.password_reset_requested", "auth.password_reset_completed"} <= actions


async def test_unknown_or_inactive_email_gets_the_same_answer_and_nothing_is_sent(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    member = await make_member(await make_workspace(), Role.STAFF)
    await session.execute(update(User).where(User.id == member.user_id).values(is_active=False))
    await session.commit()
    await request(client, "nobody-here@example.com")
    await request(client, member.email)
    assert await session.scalar(select(func.count()).select_from(PasswordResetRequest)) == 0


@pytest.mark.parametrize(
    "body",
    [
        {"token": "x" * 40, "password": NEW_PASSWORD},  # unknown token
        {"token": "x" * 40, "password": "short"},  # 422 before lookup
        {"token": "x" * 40, "password": NEW_PASSWORD, "extra": 1},
    ],
)
async def test_bad_confirmations_are_refused(client: AsyncClient, body: dict[str, object]) -> None:
    r = await client.post("/api/v1/auth/password-reset/confirm", json=body)
    assert r.status_code in (400, 422)
    assert "error" in r.json()


async def test_expired_link_is_refused(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    member = await make_member(await make_workspace(), Role.SUPER_ADMIN)
    await request(client, member.email)
    _, token = await deliver(session)
    await session.execute(
        update(PasswordResetRequest).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    )
    await session.commit()
    r = await client.post(
        "/api/v1/auth/password-reset/confirm", json={"token": token, "password": NEW_PASSWORD}
    )
    assert r.status_code == 400


async def test_send_is_idempotent_and_a_failed_connection_sends_nothing(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    member = await make_member(await make_workspace(), Role.STAFF)
    await request(client, member.email)
    reset_id = await session.scalar(select(PasswordResetRequest.id))
    assert reset_id is not None
    sm, settings = get_sessionmaker(), get_settings()

    down = FakeEmailProvider(connect_errors=[EmailUnavailableError("smtp_unavailable")])
    with pytest.raises(EmailUnavailableError):
        await password_reset.send_reset(sm, settings, reset_id, down)
    assert down.sent == []

    ok = FakeEmailProvider()
    assert await password_reset.send_reset(sm, settings, reset_id, ok) == "sent"
    assert await password_reset.send_reset(sm, settings, reset_id, ok) == "skipped"
    assert len(ok.sent) == 1
    assert await password_reset.send_reset(sm, settings, uuid.uuid4(), ok) == "skipped"


async def test_reset_requests_are_rate_limited(client: AsyncClient) -> None:
    codes = [
        (
            await client.post("/api/v1/auth/password-reset", json={"email": "flood@example.com"})
        ).status_code
        for _ in range(4)
    ]
    assert codes == [202, 202, 202, 429]
