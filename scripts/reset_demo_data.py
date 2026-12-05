#!/usr/bin/env python3
"""Deletes ALL data of exactly one workspace (default use: the demo), so `make seed` can rebuild it.

Local/test environments only; needs --yes (without it, prints a dry-run summary of row counts).
Every deletion is scoped by the workspace ID:
- object storage: every object under `workspaces/<id>/` in both buckets;
- Milvus: the vector repository's workspace-scoped delete;
- PostgreSQL: one transaction with the audit purge flag, children before parents, then the
  memberships and the workspace; users are removed only when they have no membership left and
  use the demo e-mail domain;
- Redis is not touched: rate-limit keys embed client IP and a time window, so they cannot be
  addressed exactly, and they expire within minutes.

Run with `make reset-demo`.
"""

import argparse
import asyncio
import sys
import uuid

from sqlalchemy import Table, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_engine, get_sessionmaker
from app.models.identity import User, Workspace, WorkspaceMembership
from app.providers.storage import ObjectStorage, get_storage
from app.rag.vector_store import VectorRepository, WorkspaceScope, get_vector_repository

DEFAULT_SLUG = "ainsurtech-demo"
DEMO_EMAIL_SUFFIX = "@ainsurtech-demo.example.com"


class ResetRefused(RuntimeError):
    """The reset was not allowed to run (environment, confirmation or unknown workspace)."""


class WorkspaceNotFound(ResetRefused):
    """The workspace does not exist (or was already reset)."""


def _scoped_tables() -> list[Table]:
    """Tables with a workspace_id column, children before parents."""
    return [t for t in reversed(Base.metadata.sorted_tables) if "workspace_id" in t.c]


async def reset_workspace(
    slug: str,
    *,
    confirm: bool,
    settings: Settings | None = None,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
    storage: ObjectStorage | None = None,
    vectors: VectorRepository | None = None,
) -> dict[str, int]:
    """Returns counts per table/store (what would be deleted without `confirm`)."""
    settings = settings or get_settings()
    if settings.app_env not in ("local", "test"):
        raise ResetRefused(f"refusing to run with APP_ENV={settings.app_env}")
    sessionmaker = sessionmaker or get_sessionmaker()
    tables = _scoped_tables()

    async with sessionmaker() as session:
        workspace_id = await session.scalar(select(Workspace.id).where(Workspace.slug == slug))
        if workspace_id is None:
            raise WorkspaceNotFound(f"workspace {slug!r} not found")
        counts: dict[str, int] = {}
        for table in tables:
            counts[table.name] = int(
                await session.scalar(
                    select(func.count())
                    .select_from(table)
                    .where(table.c.workspace_id == workspace_id)
                )
                or 0
            )
        counts["workspaces"] = 1
        demo_users = await _demo_user_ids(session, workspace_id)
        counts["users (candidates)"] = len(demo_users)

    scope = WorkspaceScope(workspace_id)
    storage = storage or get_storage()
    vectors = vectors or get_vector_repository()
    counts["vectors"] = await vectors.count_workspace(scope)
    if not confirm:
        return counts

    # Outside the transaction: external calls never run while a database transaction is open.
    counts["objects"] = 0
    for bucket in (storage.uploads, storage.artifacts):
        counts["objects"] += await storage.delete_workspace_objects(bucket, workspace_id)
    await vectors.delete_workspace(scope)

    deleted: dict[str, int] = {}
    async with sessionmaker() as session, session.begin():
        await session.execute(text("SET LOCAL app.audit_purge = 'on'"))
        for table in tables:
            result = await session.execute(
                delete(table).where(table.c.workspace_id == workspace_id)
            )
            deleted[table.name] = int(result.rowcount or 0)  # type: ignore[attr-defined]
        await session.execute(delete(Workspace).where(Workspace.id == workspace_id))
        # Users are shared: only demo-domain users without any remaining membership go.
        orphaned = (
            await session.scalars(
                select(User.id).where(
                    User.id.in_(demo_users),
                    ~select(WorkspaceMembership.id)
                    .where(WorkspaceMembership.user_id == User.id)
                    .exists(),
                )
            )
        ).all()
        if orphaned:
            result = await session.execute(delete(User).where(User.id.in_(orphaned)))
            deleted["users"] = int(result.rowcount or 0)  # type: ignore[attr-defined]
        deleted["workspaces"] = 1
    deleted["vectors"] = counts["vectors"]
    deleted["objects"] = counts["objects"]
    return deleted


async def _demo_user_ids(session: AsyncSession, workspace_id: uuid.UUID) -> list[uuid.UUID]:
    rows = await session.scalars(
        select(User.id)
        .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
        .where(
            WorkspaceMembership.workspace_id == workspace_id,
            User.email.like(f"%{DEMO_EMAIL_SUFFIX}"),
        )
    )
    return list(rows)


async def _main(args: argparse.Namespace) -> int:
    try:
        counts = await reset_workspace(args.workspace_slug, confirm=args.yes)
    except WorkspaceNotFound:
        print(f"Nothing to reset: workspace {args.workspace_slug!r} does not exist.")
        return 0  # already reset: running twice is fine
    except ResetRefused as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 1
    finally:
        await get_engine().dispose()
    label = "Deleted" if args.yes else "Dry run (nothing deleted; pass --yes). Would delete"
    print(f"{label} for workspace {args.workspace_slug!r}:")
    for name, n in counts.items():
        if n:
            print(f"  {name}: {n}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--workspace-slug", default=DEFAULT_SLUG)
    parser.add_argument("--yes", action="store_true", help="actually delete")
    return parser


def main() -> int:
    return asyncio.run(_main(build_parser().parse_args()))


if __name__ == "__main__":
    sys.exit(main())
