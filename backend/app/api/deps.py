from collections.abc import Awaitable, Callable
from typing import Annotated

import structlog
from fastapi import Depends, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import AuthenticationError, PreconditionRequiredError
from app.core.permissions import Permission
from app.core.principal import Principal
from app.core.security import decode_access_token
from app.db.session import get_session
from app.repositories import identity as identity_repo
from app.services.rate_limit import RateLimiter, get_rate_limiter

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
LimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]
_bearer = HTTPBearer(auto_error=False)


async def get_principal(
    session: SessionDep,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if credentials is None:
        raise AuthenticationError("Authentication required")
    claims = decode_access_token(settings, credentials.credentials)
    principal = await identity_repo.load_principal(session, claims.user_id, claims.workspace_id)
    if principal is None:
        raise AuthenticationError("Session is no longer valid")
    structlog.contextvars.bind_contextvars(
        user_id=str(principal.user_id), workspace_id=str(principal.workspace_id)
    )
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require(permission: Permission) -> Callable[[Principal], Awaitable[Principal]]:
    async def dependency(principal: CurrentPrincipal) -> Principal:
        principal.require(permission)
        return principal

    return dependency


def parse_if_match(if_match: Annotated[str | None, Header()] = None) -> int:
    """Accepts `"3"` or `W/"3"`; the value is the entity version from the ETag."""
    if not if_match:
        raise PreconditionRequiredError("If-Match header with the current version is required")
    value = if_match.strip().removeprefix("W/").strip('"')
    if not value.isdigit():
        raise PreconditionRequiredError("If-Match must contain an entity version")
    return int(value)


ExpectedVersion = Annotated[int, Depends(parse_if_match)]


def etag(version: int) -> str:
    return f'W/"{version}"'
