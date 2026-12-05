"""Forgot-password flow.

1. `request_reset` (HTTP): for an active user, adds a reset row and an outbox event in one
   transaction. The response is identical whether or not the email exists.
2. `send_reset` (email worker): creates a random token, stores only its hash, emails the link.
   The token travels in the URL fragment, so it never reaches server logs or Referer headers.
3. `confirm_reset` (HTTP): a valid, unexpired, unused token sets the new password once, retires
   every other open request and revokes all of the user's sessions.
"""

import uuid
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import hash_password_async, hash_token, new_opaque_token
from app.models.identity import PasswordResetRequest, RefreshToken, User
from app.models.jobs import OutboxEvent
from app.providers.email import EmailProvider, OutgoingEmail, mask_email, message_id_for
from app.repositories import identity as repo
from app.services import audit

log = structlog.get_logger("password_reset")
SEND_TASK = "email.password_reset"
INVALID_LINK = "This reset link is invalid or has expired. Request a new one."


async def request_reset(session: AsyncSession, settings: Settings, email: str) -> None:
    user = await repo.get_user_by_email(session, email)
    if user is None or not user.is_active:
        return  # same response as success: no account discovery
    reset = PasswordResetRequest(
        id=uuid.uuid4(),
        user_id=user.id,
        expires_at=datetime.now(UTC) + timedelta(minutes=settings.password_reset_minutes),
    )
    session.add(reset)
    session.add(
        OutboxEvent(task_name=SEND_TASK, queue="email", payload={"reset_id": str(reset.id)})
    )
    audit.record(
        session,
        actor_type="system",
        action="auth.password_reset_requested",
        entity_type="user",
        entity_id=user.id,
    )
    await session.commit()


async def send_reset(
    sessionmaker: async_sessionmaker[AsyncSession],
    settings: Settings,
    reset_id: uuid.UUID,
    provider: EmailProvider,
) -> str:
    """Idempotent: a request that was sent, used or has expired is skipped."""
    token = new_opaque_token()
    async with sessionmaker() as session:
        reset = await session.get(PasswordResetRequest, reset_id, with_for_update=True)
        now = datetime.now(UTC)
        if reset is None or reset.sent_at or reset.used_at or reset.expires_at <= now:
            return "skipped"
        user = await session.get_one(User, reset.user_id)
        recipient, name = user.email, user.full_name
        reset.token_hash = hash_token(token)  # a retry replaces it, so only the newest link works
        minutes = max(1, int((reset.expires_at - now).total_seconds() // 60))
        await session.commit()

    link = f"{settings.public_web_url.rstrip('/')}/reset-password#token={token}"
    email = OutgoingEmail(
        message_id=message_id_for(settings, f"reset-{reset_id}"),
        recipient=recipient,
        subject="Reset your AInsurtech Proposal AI password",
        body=(
            f"Hello {name},\n\n"
            "We received a request to reset the password for your account.\n"
            f"Open this link within {minutes} minutes to choose a new password:\n\n{link}\n\n"
            "If you did not ask for this, ignore this email: your password stays the same.\n\n"
            "AInsurtech Proposal AI"
        ),
    )
    connection = await provider.connect()  # transport errors propagate for the task to retry
    try:
        await connection.send(email)
    finally:
        await connection.close()

    async with sessionmaker() as session:
        await session.execute(
            update(PasswordResetRequest)
            .where(PasswordResetRequest.id == reset_id)
            .values(sent_at=datetime.now(UTC))
        )
        await session.commit()
    log.info("password_reset_sent", recipient=mask_email(recipient))
    return "sent"


async def confirm_reset(session: AsyncSession, token: str, password: str) -> None:
    now = datetime.now(UTC)
    reset = await session.scalar(
        select(PasswordResetRequest)
        .where(PasswordResetRequest.token_hash == hash_token(token))
        .with_for_update()
    )
    if reset is None or reset.used_at is not None or reset.expires_at <= now:
        raise AppError(INVALID_LINK, code="invalid_reset_token")
    user = await session.get_one(User, reset.user_id)
    if not user.is_active:
        raise AppError(INVALID_LINK, code="invalid_reset_token")
    user.password_hash = await hash_password_async(password)
    await session.execute(
        update(PasswordResetRequest)
        .where(PasswordResetRequest.user_id == user.id, PasswordResetRequest.used_at.is_(None))
        .values(used_at=now)
    )
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    audit.record(
        session,
        actor_type="user",
        action="auth.password_reset_completed",
        entity_type="user",
        entity_id=user.id,
    )
    await session.commit()
