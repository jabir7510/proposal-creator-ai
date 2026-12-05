from typing import Annotated

from fastapi import APIRouter, Cookie, Header, Request, Response

from app.api.deps import CurrentPrincipal, LimiterDep, SessionDep, SettingsDep
from app.core.config import Settings
from app.core.errors import AuthenticationError, PermissionDeniedError
from app.core.security import new_opaque_token, tokens_match
from app.models.identity import User, Workspace
from app.schemas.auth import (
    AcceptedOut,
    LoginRequest,
    MeOut,
    PasswordResetConfirmIn,
    PasswordResetIn,
    TokenOut,
)
from app.services import auth as auth_service
from app.services import password_reset
from app.services.rate_limit import enforce

router = APIRouter(tags=["auth"])
REFRESH_COOKIE = "pa_refresh"
CSRF_COOKIE = "pa_csrf"
REFRESH_PATH = "/api/v1/auth"


def _set_cookies(response: Response, settings: Settings, refresh_token: str) -> None:
    max_age = settings.refresh_token_days * 86400
    secure = not settings.is_dev
    response.set_cookie(
        REFRESH_COOKIE,
        refresh_token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="strict",
        path=REFRESH_PATH,
    )
    # Double-submit CSRF token: readable by the page, echoed in X-CSRF-Token.
    response.set_cookie(
        CSRF_COOKIE, new_opaque_token(), max_age=max_age, secure=secure, samesite="strict"
    )


def _clear_cookies(response: Response) -> None:
    response.delete_cookie(REFRESH_COOKIE, path=REFRESH_PATH)
    response.delete_cookie(CSRF_COOKIE)


def _token_out(settings: Settings, result: auth_service.Session) -> TokenOut:
    return TokenOut(
        access_token=result.access_token,
        expires_in=settings.access_token_minutes * 60,
        me=result.me,
    )


def _check_csrf(cookie: str | None, header: str | None) -> None:
    if not cookie or not header or not tokens_match(cookie, header):
        raise PermissionDeniedError("Missing or invalid CSRF token", code="csrf_failed")


@router.post("/auth/login", response_model=TokenOut)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> TokenOut:
    client = request.client.host if request.client else "unknown"
    await enforce(limiter, f"login:ip:{client}", limit=30, window_seconds=300)
    # Per email+IP, so an attacker elsewhere cannot lock a real user out.
    email_key = f"login:email-ip:{body.email.lower()}:{client}"
    await enforce(limiter, email_key, limit=10, window_seconds=900)
    result = await auth_service.login(
        session, settings, body.email, body.password, body.workspace_id
    )
    _set_cookies(response, settings, result.refresh_token)
    return _token_out(settings, result)


@router.post("/auth/refresh", response_model=TokenOut)
async def refresh(
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    pa_refresh: Annotated[str | None, Cookie()] = None,
    pa_csrf: Annotated[str | None, Cookie()] = None,
    x_csrf_token: Annotated[str | None, Header()] = None,
) -> TokenOut:
    _check_csrf(pa_csrf, x_csrf_token)
    if not pa_refresh:
        raise AuthenticationError("Session expired")
    try:
        result = await auth_service.refresh(session, settings, pa_refresh)
    except AuthenticationError:
        _clear_cookies(response)
        raise
    _set_cookies(response, settings, result.refresh_token)
    return _token_out(settings, result)


@router.post("/auth/logout", status_code=204)
async def logout(
    response: Response,
    session: SessionDep,
    pa_refresh: Annotated[str | None, Cookie()] = None,
    pa_csrf: Annotated[str | None, Cookie()] = None,
    x_csrf_token: Annotated[str | None, Header()] = None,
) -> None:
    _check_csrf(pa_csrf, x_csrf_token)
    if pa_refresh:
        await auth_service.logout(session, pa_refresh)
    _clear_cookies(response)


@router.get("/me", response_model=MeOut)
async def me(principal: CurrentPrincipal, session: SessionDep) -> MeOut:
    user = await session.get_one(User, principal.user_id)
    workspace = await session.get_one(Workspace, principal.workspace_id)
    return auth_service.build_me(user, workspace, principal)


RESET_ACCEPTED = (
    "If an account exists for that email, we have sent a link to reset the password. "
    "Check your inbox."
)


@router.post("/auth/password-reset", response_model=AcceptedOut, status_code=202)
async def request_password_reset(
    body: PasswordResetIn,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    limiter: LimiterDep,
) -> AcceptedOut:
    """Same answer for known and unknown emails, so accounts cannot be discovered."""
    client = request.client.host if request.client else "unknown"
    await enforce(limiter, f"pwreset:ip:{client}", limit=10, window_seconds=900)
    await enforce(limiter, f"pwreset:email-ip:{body.email.lower()}:{client}", 3, 900)
    await password_reset.request_reset(session, settings, body.email)
    return AcceptedOut(message=RESET_ACCEPTED)


@router.post("/auth/password-reset/confirm", response_model=AcceptedOut)
async def confirm_password_reset(
    body: PasswordResetConfirmIn, request: Request, session: SessionDep, limiter: LimiterDep
) -> AcceptedOut:
    client = request.client.host if request.client else "unknown"
    await enforce(limiter, f"pwreset-confirm:ip:{client}", limit=20, window_seconds=900)
    await password_reset.confirm_reset(session, body.token, body.password)
    return AcceptedOut(message="Your password has been changed. Sign in with the new password.")
