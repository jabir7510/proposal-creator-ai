#!/usr/bin/env python3
"""Idempotent demo seed (CLAUDE.md section 11):
- one workspace and one user per role (two sales users, so submit and approve are separate people);
- role catalogue, phase templates and an approved sample rate card;
- the public capability catalogue as approved demo records, indexed through the normal job path;
- a fictional prospect for the demo script (files are uploaded during the demo, not here).
Passwords come from DEMO_USER_PASSWORD.

Run with `make seed`.
"""

import asyncio
import sys
import uuid
from datetime import UTC, datetime

from seed_estimation import seed_estimation
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.permissions import Role
from app.core.security import hash_password_async
from app.db.session import get_engine, get_sessionmaker
from app.models.identity import User, Workspace, WorkspaceMembership
from app.models.knowledge import Capability, CapabilityStatus
from app.models.prospects import ConsentStatus, LeadSource, Prospect
from app.services.capabilities import _enqueue_index, load_catalog_file

DEMO_PROSPECT = "Northwind Mutual Insurance (fictional)"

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
        if workspace_id is None:
            raise RuntimeError("workspace was not created")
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
        await seed_estimation(
            session, workspace_id, ids[USERS[0][0]], ids["approver@ainsurtech-demo.example.com"]
        )
        capabilities = await seed_capabilities(session, workspace_id, ids[USERS[0][0]])
        await seed_prospect(session, workspace_id, ids["sales@ainsurtech-demo.example.com"])
    await get_engine().dispose()
    print(f"Capabilities newly approved and queued for indexing: {capabilities}")
    print(f"Workspace '{WORKSPACE_SLUG}' ready. Users (password = DEMO_USER_PASSWORD in .env):")
    for email, _, role in USERS:
        print(f"  {role.value:9} {email}")
    return 0


async def seed_capabilities(
    session: AsyncSession, workspace_id: uuid.UUID, admin: uuid.UUID
) -> int:
    """Inserts catalogue entries as approved demo records (existing keys are left untouched) and
    queues indexing jobs; the outbox relay and ingestion worker index them."""
    now = datetime.now(UTC)
    rows = [
        {
            "id": uuid.uuid4(),
            "workspace_id": workspace_id,
            "created_by": admin,
            "status": CapabilityStatus.APPROVED,
            "reviewed_by": admin,
            "reviewed_at": now,
            "review_note": "Demo seed: summary taken from the public website; confirm before use",
            "revision": 1,
            "version": 1,
            **e.model_dump(mode="json", exclude={"evidence_date"}),
            "evidence_date": e.evidence_date or now.date(),
        }
        for e in load_catalog_file()
    ]
    inserted = list(
        (
            await session.scalars(
                insert(Capability)
                .values(rows)
                .on_conflict_do_nothing(index_elements=["workspace_id", "key"])
                .returning(Capability)
            )
        ).all()
    )
    for capability in inserted:
        _enqueue_index(session, capability, admin)
    await session.commit()
    return len(inserted)


async def seed_prospect(session: AsyncSession, workspace_id: uuid.UUID, owner: uuid.UUID) -> None:
    exists = await session.scalar(
        select(Prospect.id).where(
            Prospect.workspace_id == workspace_id, Prospect.company_name == DEMO_PROSPECT
        )
    )
    if exists is None:
        session.add(
            Prospect(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                company_name=DEMO_PROSPECT,
                industry="Insurance",
                region="Fictional",
                lead_source=LeadSource.MANUAL,
                problem_statement=(
                    "Synthetic demo lead: wants faster claims intake, policy servicing automation "
                    "and AI-assisted underwriting triage."
                ),
                consent_status=ConsentStatus.UNKNOWN,
                owner_id=owner,
            )
        )
        await session.commit()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
