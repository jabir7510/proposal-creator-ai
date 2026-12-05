from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import Role
from tests.integration.conftest import PASSWORD, MakeMember, MakeWorkspace, login


async def test_login_me_refresh_logout(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    member = await make_member(await make_workspace(), Role.STAFF)
    headers = await login(client, member)
    me = await client.get("/api/v1/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["role"] == "staff"
    assert "proposal:approve" not in me.json()["permissions"]

    csrf = client.cookies["pa_csrf"]
    old_refresh = client.cookies.get("pa_refresh", path="/api/v1/auth")
    assert old_refresh
    assert (await client.post("/api/v1/auth/refresh")).status_code == 403  # no CSRF header
    rotated = await client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert rotated.status_code == 200

    # Replaying the rotated-out token revokes the whole family.
    client.cookies.set("pa_refresh", old_refresh, path="/api/v1/auth")
    replay = await client.post(
        "/api/v1/auth/refresh", headers={"X-CSRF-Token": client.cookies["pa_csrf"]}
    )
    assert replay.status_code == 401


async def test_invalid_credentials_are_generic(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    member = await make_member(await make_workspace(), Role.STAFF)
    wrong = await client.post(
        "/api/v1/auth/login", json={"email": member.email, "password": "x" * 20}
    )
    unknown = await client.post(
        "/api/v1/auth/login", json={"email": "nobody@example.com", "password": PASSWORD}
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error"]["message"] == unknown.json()["error"]["message"]


async def test_login_rate_limited(client: AsyncClient) -> None:
    """10 failures for one email from one IP block that pair only."""
    for _ in range(10):
        await client.post("/api/v1/auth/login", json={"email": "a@example.com", "password": "pw"})
    response = await client.post(
        "/api/v1/auth/login", json={"email": "a@example.com", "password": "pw"}
    )
    assert response.status_code == 429


async def test_tampered_or_missing_token_rejected(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/me")).status_code == 401
    bad = await client.get("/api/v1/me", headers={"Authorization": "Bearer abc.def.ghi"})
    assert bad.status_code == 401


async def test_audit_log_is_append_only(
    client: AsyncClient,
    session: AsyncSession,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    member = await make_member(await make_workspace(), Role.STAFF)
    await login(client, member)
    for statement in ("UPDATE audit_events SET action = 'x'", "DELETE FROM audit_events"):
        try:
            await session.execute(text(statement))
            raise AssertionError("audit mutation was allowed")
        except DBAPIError as exc:
            assert "append-only" in str(exc)
            await session.rollback()


async def test_failed_logins_elsewhere_do_not_lock_out_the_user(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    """Finding 6: the email limit is keyed by email+IP."""
    member = await make_member(await make_workspace(), Role.STAFF)
    attacker = {"X-Forwarded-For": "ignored"}  # client IP is never taken from headers
    for _ in range(12):
        await client.post(
            "/api/v1/auth/login",
            json={"email": member.email, "password": "wrong-password-x"},
            headers=attacker,
        )
    # A request from a different client address still succeeds.
    transport = client._transport
    assert isinstance(transport, ASGITransport)
    other = ASGITransport(app=transport.app, client=("198.51.100.7", 1234))
    async with AsyncClient(transport=other, base_url="http://test") as victim:
        ok = await victim.post(
            "/api/v1/auth/login", json={"email": member.email, "password": PASSWORD}
        )
    assert ok.status_code == 200
