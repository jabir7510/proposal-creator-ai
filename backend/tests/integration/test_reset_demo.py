"""Scoped demo reset: deletes everything of one workspace (PostgreSQL, Garage, Milvus) and nothing
of another. Uses real Garage and Milvus with unique workspaces and a per-run collection."""

import importlib.util
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.permissions import Role
from app.domain.contracts import KnowledgeDomain, SourceType
from app.models.audit import AuditEvent
from app.models.identity import User, Workspace, WorkspaceMembership
from app.models.proposals import Proposal, ProposalRevision
from app.models.prospects import Prospect
from app.providers.storage import get_storage
from app.rag.vector_store import VectorRepository, VectorRow, WorkspaceScope
from tests.integration.conftest import MakeMember, MakeWorkspace
from tests.t2_support import make_prospect, sessionmaker, vectors  # noqa: F401

_path = Path(__file__).resolve().parents[3] / "scripts" / "reset_demo_data.py"
_spec = importlib.util.spec_from_file_location("reset_demo_data", _path)
assert _spec and _spec.loader
reset_mod = importlib.util.module_from_spec(_spec)
sys.modules["reset_demo_data"] = reset_mod
_spec.loader.exec_module(reset_mod)


@dataclass
class Seeded:
    workspace_id: uuid.UUID
    slug: str
    user_email: str


async def seed(
    session: AsyncSession,
    vectors_repo: VectorRepository,
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
    demo_email: bool,
) -> Seeded:
    slug = f"reset-{uuid.uuid4().hex[:8]}"
    ws_id = await make_workspace(slug)
    member = await make_member(ws_id, Role.STAFF)
    email = member.email
    if demo_email:
        email = f"u-{uuid.uuid4().hex[:8]}@ainsurtech-demo.example.com"
        user = await session.get(User, member.user_id)
        assert user
        user.email = email
        await session.commit()
    prospect = await make_prospect(session, ws_id)
    proposal = Proposal(
        id=uuid.uuid4(), workspace_id=ws_id, prospect_id=prospect.id, title="Demo proposal"
    )
    session.add(proposal)
    await session.flush()
    session.add(
        ProposalRevision(
            id=uuid.uuid4(),
            workspace_id=ws_id,
            proposal_id=proposal.id,
            number=1,
            content={},
            content_hash="0" * 64,
        )
    )
    session.add(
        AuditEvent(
            workspace_id=ws_id,
            actor_type="system",
            action="prospect.created",
            entity_type="prospect",
            prospect_id=prospect.id,
        )
    )
    await session.commit()
    storage = get_storage()
    key = f"workspaces/{ws_id}/prospects/{prospect.id}/uploads/{uuid.uuid4()}/a.txt"
    await storage.put_bytes(storage.uploads, key, b"x", content_type="text/plain")
    await storage.put_bytes(storage.artifacts, key, b"x", content_type="text/plain")
    await vectors_repo.upsert(
        [
            VectorRow(
                chunk_id=uuid.uuid4(),
                workspace_id=ws_id,
                prospect_id=prospect.id,
                domain=KnowledgeDomain.PROSPECT,
                source_type=next(iter(SourceType)),
                source_id=uuid.uuid4(),
                source_revision=1,
                catalog_status="n/a",
                chunk_hash="h",
                text="synthetic chunk",
                dense=[0.1] * vectors_repo.dimensions,
            )
        ]
    )
    return Seeded(ws_id, slug, email)


async def counts(session: AsyncSession, ws_id: uuid.UUID, repo: VectorRepository) -> dict[str, int]:
    async def n(model: type, col: str = "workspace_id") -> int:
        return int(
            await session.scalar(
                select(func.count()).select_from(model).where(getattr(model, col) == ws_id)
            )
            or 0
        )

    storage = get_storage()
    prefix = f"workspaces/{ws_id}/"
    objects = 0
    for bucket in (storage.uploads, storage.artifacts):
        resp = storage._client.list_objects_v2(Bucket=bucket, Prefix=prefix)
        objects += len(resp.get("Contents", []))
    return {
        "workspaces": await n(Workspace, "id"),
        "memberships": await n(WorkspaceMembership),
        "prospects": await n(Prospect),
        "proposals": await n(Proposal),
        "revisions": await n(ProposalRevision),
        "audit": await n(AuditEvent),
        "objects": objects,
        "vectors": await repo.count_workspace(WorkspaceScope(ws_id)),
    }


async def test_reset_deletes_only_target_workspace(
    session: AsyncSession,
    vectors: VectorRepository,  # noqa: F811
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    a = await seed(session, vectors, make_workspace, make_member, demo_email=True)
    b = await seed(session, vectors, make_workspace, make_member, demo_email=True)
    before_b = await counts(session, b.workspace_id, vectors)
    assert all(v >= 1 for v in before_b.values())

    # Dry run changes nothing.
    dry = await reset_mod.reset_workspace(a.slug, confirm=False, vectors=vectors)
    assert dry["prospects"] == 1 and dry["audit_events"] == 1
    assert (await counts(session, a.workspace_id, vectors))["prospects"] == 1

    result = await reset_mod.reset_workspace(a.slug, confirm=True, vectors=vectors)
    assert result["workspaces"] == 1 and result["users"] == 1 and result["objects"] == 2
    session.expire_all()
    after_a = await counts(session, a.workspace_id, vectors)
    assert all(v == 0 for v in after_a.values()), after_a
    assert await session.scalar(select(User.id).where(User.email == a.user_email)) is None
    assert await counts(session, b.workspace_id, vectors) == before_b
    assert await session.scalar(select(User.id).where(User.email == b.user_email)) is not None

    # Idempotent: the workspace is gone, so a second run refuses cleanly.
    with pytest.raises(reset_mod.ResetRefused, match="not found"):
        await reset_mod.reset_workspace(a.slug, confirm=True, vectors=vectors)


async def test_shared_and_non_demo_users_survive(
    session: AsyncSession,
    vectors: VectorRepository,  # noqa: F811
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    a = await seed(session, vectors, make_workspace, make_member, demo_email=True)
    b = await seed(session, vectors, make_workspace, make_member, demo_email=False)
    # Demo-domain user of A that is also a member of B: must survive.
    shared = await session.scalar(select(User).where(User.email == a.user_email))
    assert shared
    session.add(
        WorkspaceMembership(workspace_id=b.workspace_id, user_id=shared.id, role=Role.SUPER_ADMIN)
    )
    await session.commit()
    await reset_mod.reset_workspace(a.slug, confirm=True, vectors=vectors)
    session.expire_all()
    assert await session.scalar(select(User.id).where(User.email == a.user_email)) is not None

    # Non-demo-domain user of B survives B's reset.
    await reset_mod.reset_workspace(b.slug, confirm=True, vectors=vectors)
    session.expire_all()
    assert await session.scalar(select(User.id).where(User.email == b.user_email)) is not None


async def test_audit_stays_protected_outside_reset(
    session: AsyncSession,
    vectors: VectorRepository,  # noqa: F811
    make_workspace: MakeWorkspace,
    make_member: MakeMember,
) -> None:
    a = await seed(session, vectors, make_workspace, make_member, demo_email=True)
    with pytest.raises(DBAPIError):
        await session.execute(
            text("DELETE FROM audit_events WHERE workspace_id = :w"), {"w": a.workspace_id}
        )
    await session.rollback()
    await reset_mod.reset_workspace(a.slug, confirm=True, vectors=vectors)


@pytest.mark.parametrize("env", ["staging", "production"])
async def test_refuses_outside_local_and_test(env: str, make_workspace: MakeWorkspace) -> None:
    slug = f"reset-{uuid.uuid4().hex[:8]}"
    await make_workspace(slug)
    settings = get_settings().model_construct(**{**get_settings().model_dump(), "app_env": env})
    with pytest.raises(reset_mod.ResetRefused, match="APP_ENV"):
        await reset_mod.reset_workspace(slug, confirm=True, settings=settings)
    async with sessionmaker()() as s:
        assert await s.scalar(select(Workspace.id).where(Workspace.slug == slug))


async def test_unknown_slug_refused() -> None:
    with pytest.raises(reset_mod.ResetRefused, match="not found"):
        await reset_mod.reset_workspace(f"nope-{uuid.uuid4().hex}", confirm=True)


def test_cli_requires_yes_flag_for_deletion() -> None:
    parser_args = reset_mod.build_parser().parse_args(["--workspace-slug", "x"])
    assert parser_args.yes is False
