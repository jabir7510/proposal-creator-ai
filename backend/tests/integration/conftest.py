"""Integration tests run against a dedicated `<db>_test` database in the local stack."""

import os
import subprocess
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from enum import StrEnum

import asyncpg
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.permissions import Permission
from app.core.security import hash_password
from app.db import session as db_session
from app.main import create_app
from app.models.identity import User, Workspace, WorkspaceMembership, WorkspaceRole
from app.services.rate_limit import MemoryRateLimiter, get_rate_limiter

PASSWORD = "correct-horse-battery-1"
_base = Settings().database_url.get_secret_value()
# Parallel worktrees set TEST_DATABASE_NAME so their test runs never share a database.
TEST_DB_NAME = os.environ.get("TEST_DATABASE_NAME", "proposal_ai_test")
if not TEST_DB_NAME.replace("_", "").isalnum() or not TEST_DB_NAME.startswith("proposal_ai_test"):
    raise RuntimeError("TEST_DATABASE_NAME must start with proposal_ai_test")
TEST_DB_URL = _base.rsplit("/", 1)[0] + f"/{TEST_DB_NAME}"
os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ.setdefault("JWT_SECRET_KEY", "t" * 48)
os.environ["PUBLIC_INTAKE_WORKSPACE_SLUG"] = "intake-ws"
get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    import asyncio

    async def create() -> None:
        admin = await asyncpg.connect(_base.replace("+asyncpg", ""))
        try:
            exists = await admin.fetchval(
                "SELECT 1 FROM pg_database WHERE datname = $1", TEST_DB_NAME
            )
            if not exists:
                await admin.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')
        finally:
            await admin.close()

    asyncio.run(create())
    env = {**os.environ, "DATABASE_URL": TEST_DB_URL}
    subprocess.run(["alembic", "upgrade", "head"], check=True, env=env)  # noqa: S607
    yield


@pytest.fixture(autouse=True)
async def clean_tables() -> AsyncIterator[None]:
    yield
    async with db_session.get_engine().begin() as conn:
        tables = await conn.scalars(
            text(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                "AND tablename <> 'alembic_version'"
            )
        )
        names = ", ".join(tables)
        if names:
            await conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    async with db_session.get_sessionmaker()() as s:
        yield s


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    app = create_app()
    limiter = MemoryRateLimiter()
    app.dependency_overrides[get_rate_limiter] = lambda: limiter
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


class Role(StrEnum):
    """Test-only role presets mapped to Super Admin or workspace custom roles."""

    ADMIN = "admin"
    SALES = "sales"
    APPROVER = "approver"
    REVIEWER = "reviewer"


_READ = {Permission.PROSPECT_READ, Permission.PROPOSAL_READ, Permission.CATALOG_READ}
_TEST_ROLE_PERMISSIONS: dict[Role, list[str]] = {
    Role.SALES: sorted(
        _READ
        | {
            Permission.PROSPECT_WRITE,
            Permission.DOCUMENT_WRITE,
            Permission.ANALYSIS_RUN,
            Permission.ESTIMATE_EDIT,
            Permission.PROPOSAL_EDIT,
            Permission.PROPOSAL_SUBMIT,
        }
    ),
    Role.APPROVER: sorted(
        _READ | {Permission.PROPOSAL_APPROVE, Permission.PROPOSAL_SEND, Permission.AUDIT_READ}
    ),
    Role.REVIEWER: sorted(_READ),
}


@dataclass
class Member:
    user_id: uuid.UUID
    workspace_id: uuid.UUID
    email: str
    role: Role


MakeWorkspace = Callable[..., Awaitable[uuid.UUID]]
MakeMember = Callable[[uuid.UUID, Role], Awaitable["Member"]]


@pytest.fixture
def make_workspace(session: AsyncSession) -> MakeWorkspace:
    async def create(slug: str | None = None) -> uuid.UUID:
        ws = Workspace(name=f"WS {uuid.uuid4().hex[:6]}", slug=slug or uuid.uuid4().hex[:10])
        session.add(ws)
        await session.commit()
        return ws.id

    return create


@pytest.fixture
def make_member(session: AsyncSession) -> MakeMember:
    async def create(workspace_id: uuid.UUID, role: Role) -> Member:
        email = f"{role.value}-{uuid.uuid4().hex[:8]}@example.com"
        user = User(
            email=email, full_name=role.value.title(), password_hash=hash_password(PASSWORD)
        )
        session.add(user)
        await session.flush()
        if role == Role.ADMIN:
            session.add(
                WorkspaceMembership(
                    workspace_id=workspace_id,
                    user_id=user.id,
                    is_super_admin=True,
                    custom_role_id=None,
                )
            )
        else:
            custom_role = await session.scalar(
                select(WorkspaceRole).where(
                    WorkspaceRole.workspace_id == workspace_id,
                    WorkspaceRole.name == role.value,
                )
            )
            if custom_role is None:
                custom_role = WorkspaceRole(
                    id=uuid.uuid4(),
                    workspace_id=workspace_id,
                    name=role.value,
                    description=f"Test {role.value} role",
                    permissions=_TEST_ROLE_PERMISSIONS[role],
                )
                session.add(custom_role)
                await session.flush()
            session.add(
                WorkspaceMembership(
                    workspace_id=workspace_id,
                    user_id=user.id,
                    is_super_admin=False,
                    custom_role_id=custom_role.id,
                )
            )
        await session.commit()
        return Member(user.id, workspace_id, email, role)

    return create


async def login(client: AsyncClient, member: Member) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"email": member.email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


class QueryCounter:
    def __init__(self) -> None:
        self.count = 0

    def __call__(self, *args: object) -> None:
        self.count += 1


@pytest.fixture
def query_counter() -> Iterator[QueryCounter]:
    counter = QueryCounter()
    engine = db_session.get_engine().sync_engine
    event.listen(engine, "before_cursor_execute", counter)
    yield counter
    event.remove(engine, "before_cursor_execute", counter)
