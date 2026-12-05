#!/usr/bin/env python3
"""Create (or promote) an administrator for a workspace.

    make create-admin EMAIL=you@example.com NAME="Your Name" PASSWORD='a-long-passphrase'
    make create-admin EMAIL=you@example.com NAME="Your Name"      # asks for the password

An admin holds every permission in the workspace (users, rate cards, capabilities, approval,
sending, audit, metrics). The password comes from ADMIN_PASSWORD (the make target passes
PASSWORD through it, never as a command-line argument) or a hidden prompt. It is never echoed or
logged.

- New email: the user is created with that password and made admin.
- Existing user: made admin of the workspace. A password given via PASSWORD/ADMIN_PASSWORD (or
  --reset-password with the prompt) replaces the old one; otherwise the password is unchanged.
"""

import argparse
import asyncio
import getpass
import os
import sys
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.security import hash_password_async
from app.db.session import get_engine, get_sessionmaker
from app.domain.validation import normalize_email
from app.models.identity import User, Workspace, WorkspaceMembership
from app.services import audit

MIN_PASSWORD = 12


def read_password() -> str:
    password = os.environ.get("ADMIN_PASSWORD") or None
    if password is None:
        password = getpass.getpass("Password (12+ characters): ")
        if getpass.getpass("Repeat password: ") != password:
            raise SystemExit("Passwords do not match")
    if len(password) < MIN_PASSWORD:
        raise SystemExit(f"Password must have at least {MIN_PASSWORD} characters")
    return password


async def create_admin(
    email: str, name: str, workspace_slug: str, reset_password: bool
) -> tuple[bool, bool]:
    """Returns (user_created, password_set)."""
    async with get_sessionmaker()() as session:
        workspace_id = await session.scalar(
            select(Workspace.id).where(Workspace.slug == workspace_slug)
        )
        if workspace_id is None:
            raise SystemExit(f"Workspace {workspace_slug!r} not found (run `make seed` first)")
        user = await session.scalar(select(User).where(User.email == email))
        created = user is None
        password_set = created or reset_password or bool(os.environ.get("ADMIN_PASSWORD"))
        password_hash = await hash_password_async(read_password()) if password_set else None
        if user is None:
            user = User(id=uuid.uuid4(), email=email, full_name=name, password_hash=password_hash)
            session.add(user)
            await session.flush()
        elif password_hash is not None:
            user.password_hash = password_hash
        await session.execute(
            insert(WorkspaceMembership)
            .values(
                workspace_id=workspace_id,
                user_id=user.id,
                is_super_admin=True,
                custom_role_id=None,
            )
            .on_conflict_do_update(
                index_elements=["workspace_id", "user_id"],
                set_={"is_super_admin": True, "custom_role_id": None},
            )
        )
        audit.record(
            session,
            workspace_id=workspace_id,
            actor_type="system",
            action="member.admin_granted",
            entity_type="user",
            entity_id=user.id,
            details={"created": created, "password_set": password_set},
        )
        await session.commit()
    await get_engine().dispose()
    return created, password_set


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or promote a workspace administrator")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", default="Administrator")
    parser.add_argument("--workspace-slug", default="ainsurtech-demo")
    parser.add_argument(
        "--reset-password", action="store_true", help="also set a new password for an existing user"
    )
    args = parser.parse_args()
    try:
        email = normalize_email(args.email)
    except ValueError as exc:
        raise SystemExit(f"Invalid email: {exc}") from exc
    name = " ".join(args.name.split())[:200] or "Administrator"
    created, password_set = asyncio.run(
        create_admin(email, name, args.workspace_slug, args.reset_password)
    )
    state = "created" if created else "already existed"
    pw = "password set" if password_set else "password unchanged"
    print(f"{email} {state}; now admin of {args.workspace_slug!r} ({pw}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
