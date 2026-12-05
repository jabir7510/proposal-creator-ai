#!/usr/bin/env python3
"""Idempotent demo seed: one workspace and one user per role (two sales users so that
submit and approve are done by different people). Passwords come from DEMO_USER_PASSWORD.

Run with `make seed`.
"""

import asyncio
import sys

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.config import get_settings
from app.core.permissions import Role
from app.core.security import hash_password_async
from app.db.session import get_engine, get_sessionmaker
from app.models.identity import User, Workspace, WorkspaceMembership

WORKSPACE_SLUG = "ainsurtech-demo"
USERS = [
    ("admin@ainsurtech-demo.example.com", "Demo Admin", Role.ADMIN),
    ("sales@ainsurtech-demo.example.com", "Sam Sales", Role.SALES),
    ("sales2@ainsurtech-demo.example.com", "Sana Sales", Role.SALES),
    ("approver@ainsurtech-demo.example.com", "Alex Approver", Role.APPROVER),
    ("reviewer@ainsurtech-demo.example.com", "Riya Reviewer", Role.REVIEWER),
]


async def main() -> int:
    password = get_settings().demo_user_password.get_secret_value()
    if len(password) < 12:
        print("Set DEMO_USER_PASSWORD (12+ characters) in .env first", file=sys.stderr)
        return 1
    password_hash = await hash_password_async(password)
    async with get_sessionmaker()() as session:
        await session.execute(
            insert(Workspace)
            .values(
                name="AInsurtech Demo", slug=WORKSPACE_SLUG, default_currency="USD", settings={}
            )
            .on_conflict_do_nothing(index_elements=["slug"])
        )
        workspace_id = await session.scalar(
            select(Workspace.id).where(Workspace.slug == WORKSPACE_SLUG)
        )
        await session.execute(
            insert(User)
            .values(
                [{"email": e, "full_name": n, "password_hash": password_hash} for e, n, _ in USERS]
            )
            .on_conflict_do_nothing(index_elements=["email"])
        )
        ids = dict(
            (
                await session.execute(
                    select(User.email, User.id).where(User.email.in_([u[0] for u in USERS]))
                )
            ).all()
        )
        await session.execute(
            insert(WorkspaceMembership)
            .values(
                [{"workspace_id": workspace_id, "user_id": ids[e], "role": r} for e, _, r in USERS]
            )
            .on_conflict_do_nothing(index_elements=["workspace_id", "user_id"])
        )
        await session.commit()
    await get_engine().dispose()
    print(f"Workspace '{WORKSPACE_SLUG}' ready. Users (password = DEMO_USER_PASSWORD in .env):")
    for email, _, role in USERS:
        print(f"  {role.value:9} {email}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
