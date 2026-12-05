import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, AuthenticationError
from app.core.permissions import ALL_PERMISSIONS, SUPER_ADMIN_ROLE, parse_permissions
from app.core.principal import Principal
from app.core.security import (
    create_access_token,
    hash_token,
    new_opaque_token,
    verify_password_async,
)
from app.models.identity import RefreshToken, User, Workspace
from app.repositories import identity as repo
from app.schemas.auth import MeOut, UserOut, WorkspaceOut
from app.services import audit

log = structlog.get_logger("auth")
INVALID_LOGIN = "Invalid email or password"


@dataclass
class Session:
    access_token: str
    refresh_token: str
    me: MeOut


def build_me(user: User, workspace: Workspace, principal: Principal) -> MeOut:
    return MeOut(
        user=UserOut.model_validate(user),
        workspace=WorkspaceOut.model_validate(workspace),
        role=principal.role,
        is_super_admin=principal.is_super_admin,
        permissions=sorted(principal.effective_permissions()),
    )


async def _issue(
    session: AsyncSession,
    settings: Settings,
    user: User,
    workspace: Workspace,
    principal: Principal,
    family_id: uuid.UUID,
) -> Session:
    refresh = new_opaque_token()
    session.add(
        RefreshToken(
            user_id=user.id,
            workspace_id=workspace.id,
            family_id=family_id,
            token_hash=hash_token(refresh),
            expires_at=datetime.now(UTC) + timedelta(days=settings.refresh_token_days),
        )
    )
    access = create_access_token(settings, user.id, workspace.id)
    return Session(access, refresh, build_me(user, workspace, principal))


async def login(
    session: AsyncSession,
    settings: Settings,
    email: str,
    password: str,
    workspace_id: uuid.UUID | None,
) -> Session:
    user = await repo.get_user_by_email(session, email)
    valid = await verify_password_async(password, user.password_hash if user else None)
    if user is None or not valid or not user.is_active:
        log.warning(
            "login_failed", email_hash=hashlib.sha256(email.lower().encode()).hexdigest()[:16]
        )
        raise AuthenticationError(INVALID_LOGIN, code="invalid_credentials")

    memberships = await repo.list_memberships(session, user.id)
    if workspace_id:
        memberships = [(m, w) for m, w in memberships if w.id == workspace_id]
    if not memberships:
        raise AuthenticationError(INVALID_LOGIN, code="invalid_credentials")
    if len(memberships) > 1:
        raise AppError("Choose a workspace", code="workspace_selection_required")
    membership, workspace = memberships[0]
    if membership.is_super_admin:
        principal = Principal(
            user.id,
            workspace.id,
            SUPER_ADMIN_ROLE,
            user.email,
            user.full_name,
            is_super_admin=True,
            permissions=ALL_PERMISSIONS,
        )
    else:
        custom_role = (
            await repo.get_role(session, workspace.id, membership.custom_role_id)
            if membership.custom_role_id
            else None
        )
        principal = Principal(
            user.id,
            workspace.id,
            custom_role.name if custom_role else "unassigned",
            user.email,
            user.full_name,
            is_super_admin=False,
            permissions=parse_permissions(custom_role.permissions) if custom_role else frozenset(),
            custom_role_id=custom_role.id if custom_role else None,
        )
    result = await _issue(session, settings, user, workspace, principal, uuid.uuid4())
    audit.record(
        session, principal=principal, action="auth.login", entity_type="user", entity_id=user.id
    )
    await session.commit()
    return result


async def refresh(session: AsyncSession, settings: Settings, token: str) -> Session:
    stored = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(token)).with_for_update()
    )
    now = datetime.now(UTC)
    if stored is None:
        raise AuthenticationError("Session expired")
    if stored.revoked_at is not None:
        # A rotated token was presented again: treat the whole family as stolen.
        await _revoke_family(session, stored.family_id, now)
        await session.commit()
        log.warning("refresh_token_reuse", user_id=str(stored.user_id))
        raise AuthenticationError("Session expired")
    if stored.expires_at <= now:
        raise AuthenticationError("Session expired")

    principal = await repo.load_principal(session, stored.user_id, stored.workspace_id)
    if principal is None:
        await _revoke_family(session, stored.family_id, now)
        await session.commit()
        raise AuthenticationError("Session expired")
    stored.revoked_at = now
    user = await session.get_one(User, stored.user_id)
    workspace = await session.get_one(Workspace, stored.workspace_id)
    result = await _issue(session, settings, user, workspace, principal, stored.family_id)
    await session.commit()
    return result


async def logout(session: AsyncSession, token: str) -> None:
    stored = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(token))
    )
    if stored is not None:
        await _revoke_family(session, stored.family_id, datetime.now(UTC))
        await session.commit()


async def _revoke_family(session: AsyncSession, family_id: uuid.UUID, now: datetime) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
