#!/usr/bin/env python3
"""Idempotent estimation seed: role catalogue (spec 8.1), phase templates with a fallback WBS
(spec 8.2) and one approved SAMPLE rate card in USD for the demo.

The sample rates are fictional demonstration values, not an AInsurtech price list.
`seed_demo.py` calls `seed_estimation`; run alone with
`cd backend && PYTHONPATH=. uv run python ../scripts/seed_estimation.py`.
"""

import asyncio
import sys
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.estimation import (
    EstimationRole,
    PhaseTemplate,
    RateCard,
    RateCardLine,
    RateCardStatus,
)

SAMPLE_RATE_CARD = "Sample demo rate card (USD)"

# role_key, name, responsibility, default seniority, experience band, default headcount
ROLES: list[tuple[str, str, str, str, str, str]] = [
    ("business_analyst", "Product/Business Analyst",
     "Discovery, requirements, process mapping, acceptance criteria", "mid", "Mid/Senior", "1"),
    ("solution_architect", "Solution Architect",
     "Architecture, non-functional design, technical governance", "senior", "Senior/Lead", "1"),
    ("project_manager", "Project Manager / Delivery Lead",
     "Plan, dependencies, stakeholder and delivery control", "senior", "Mid/Senior", "0.5"),
    ("backend_engineer", "Backend Engineer",
     "APIs, integrations, data models, business logic", "mid", "Junior/Mid/Senior", "1"),
    ("frontend_engineer", "Frontend Engineer",
     "React UI, workflows, dashboards and accessibility", "mid", "Junior/Mid/Senior", "1"),
    ("ai_ml_engineer", "AI/ML Engineer",
     "RAG, extraction, evaluation, model integration and guardrails", "senior", "Mid/Senior", "1"),
    ("qa_engineer", "QA Engineer",
     "Test strategy, automation, integration and UAT support", "mid", "Mid/Senior", "1"),
    ("devops_engineer", "DevOps / Security Engineer",
     "CI/CD, deployment, observability, security and reliability", "mid", "Mid/Senior", "0.5"),
    ("domain_sme", "Domain SME",
     "Insurance, regulatory and business validation", "specialist", "Specialist / part-time",
     "0.25"),
]  # fmt: skip


def _t(
    code: str, name: str, phase: str, category: str, role: str, seniority: str,
    low: int, likely: int, high: int, deps: tuple[str, ...] = (),
) -> dict[str, Any]:  # fmt: skip
    return {
        "code": code,
        "name": name,
        "description": f"{name} (standard template task; review against the prospect's scope).",
        "deliverable": name,
        "acceptance_criteria": "Reviewed and accepted by the client product owner.",
        "phase": phase,
        "category": category,
        "role_key": role,
        "seniority": seniority,
        "effort_low_hours": str(low),
        "effort_likely_hours": str(likely),
        "effort_high_hours": str(high),
        "depends_on": list(deps),
        "requirement_codes": [],
        "uncertainty": "medium",
        "rationale": "Template effort range for a typical insurance software engagement.",
    }


# phase_key, name, depends on, default tasks
PHASES: list[tuple[str, str, list[str], list[dict[str, Any]]]] = [
    ("discovery", "Discovery and validation", [], [
        _t("DIS-1", "Stakeholder workshops and requirement validation", "discovery", "discovery",
           "business_analyst", "senior", 24, 32, 48),
        _t("DIS-2", "Delivery plan and governance set-up", "discovery", "delivery_management",
           "project_manager", "senior", 8, 12, 20),
        _t("DIS-3", "Insurance domain and regulatory validation", "discovery", "discovery",
           "domain_sme", "specialist", 8, 12, 20, ("DIS-1",)),
    ]),
    ("architecture_design", "Solution architecture and UX/design", ["discovery"], [
        _t("ARC-1", "Solution architecture and non-functional design", "architecture_design",
           "design", "solution_architect", "lead", 24, 40, 60, ("DIS-1",)),
        _t("ARC-2", "UX flows and wireframes", "architecture_design", "design",
           "frontend_engineer", "mid", 16, 24, 40, ("DIS-1",)),
    ]),
    ("foundation", "Foundation and environment setup", ["architecture_design"], [
        _t("FND-1", "Environments, CI/CD and observability", "foundation", "devops",
           "devops_engineer", "mid", 16, 24, 40, ("ARC-1",)),
    ]),
    ("core_implementation", "Core implementation and configuration", ["foundation"], [
        _t("CORE-1", "Core services, data model and business rules", "core_implementation",
           "custom_development", "backend_engineer", "senior", 60, 80, 120, ("FND-1",)),
        _t("CORE-2", "User interface and workflows", "core_implementation", "custom_development",
           "frontend_engineer", "mid", 40, 60, 96, ("ARC-2", "FND-1")),
        _t("MGT-1", "Delivery management and reporting", "core_implementation",
           "delivery_management", "project_manager", "senior", 40, 60, 80, ("DIS-2",)),
    ]),
    ("integrations_migration", "Integrations and data migration", ["core_implementation"], [
        _t("INT-1", "Core system integrations", "integrations_migration", "integration",
           "backend_engineer", "mid", 32, 48, 80, ("CORE-1",)),
        _t("INT-2", "Data migration and reconciliation", "integrations_migration", "migration",
           "backend_engineer", "mid", 16, 24, 48, ("CORE-1",)),
    ]),
    ("ai_specialist", "AI/analytics or specialist workstream", ["core_implementation"], []),
    ("qa_security", "QA, security and performance testing", ["integrations_migration"], [
        _t("QA-1", "Test automation and system testing", "qa_security", "qa", "qa_engineer",
           "mid", 32, 48, 72, ("CORE-2", "INT-1", "INT-2")),
        _t("QA-2", "Security and performance testing", "qa_security", "security",
           "devops_engineer", "senior", 12, 16, 28, ("INT-1",)),
    ]),
    ("uat_release", "UAT, training and release", ["qa_security"], [
        _t("UAT-1", "UAT support and user training", "uat_release", "training",
           "business_analyst", "mid", 16, 24, 40, ("QA-1", "QA-2")),
        _t("UAT-2", "Production release", "uat_release", "devops", "devops_engineer", "mid",
           8, 12, 20, ("UAT-1",)),
    ]),
    ("hypercare", "Hypercare and handover", ["uat_release"], [
        _t("HYP-1", "Hypercare support and handover", "hypercare", "delivery_management",
           "backend_engineer", "mid", 16, 24, 40, ("UAT-2",)),
    ]),
]  # fmt: skip

# Fictional demonstration rates (USD per hour).
SAMPLE_RATES: list[tuple[str, str, str]] = [
    ("business_analyst", "mid", "95.00"), ("business_analyst", "senior", "120.00"),
    ("solution_architect", "senior", "150.00"), ("solution_architect", "lead", "175.00"),
    ("project_manager", "mid", "100.00"), ("project_manager", "senior", "125.00"),
    ("backend_engineer", "junior", "70.00"), ("backend_engineer", "mid", "95.00"),
    ("backend_engineer", "senior", "125.00"),
    ("frontend_engineer", "junior", "65.00"), ("frontend_engineer", "mid", "90.00"),
    ("frontend_engineer", "senior", "115.00"),
    ("ai_ml_engineer", "mid", "110.00"), ("ai_ml_engineer", "senior", "145.00"),
    ("qa_engineer", "mid", "80.00"), ("qa_engineer", "senior", "100.00"),
    ("devops_engineer", "mid", "100.00"), ("devops_engineer", "senior", "130.00"),
    ("domain_sme", "specialist", "160.00"),
]  # fmt: skip


async def seed_estimation(
    session: AsyncSession, workspace_id: uuid.UUID, admin_id: uuid.UUID, approver_id: uuid.UUID
) -> None:
    """Upserts roles and phase templates; adds the approved sample rate card once, and only if
    the workspace has no approved card yet. Commits."""
    role_rows = [
        {
            "workspace_id": workspace_id,
            "role_key": key,
            "name": name,
            "responsibility": resp,
            "default_seniority": seniority,
            "experience_band": band,
            "default_allocation": Decimal(alloc),
            "sort_order": i,
            "is_active": True,
        }
        for i, (key, name, resp, seniority, band, alloc) in enumerate(ROLES)
    ]
    stmt = insert(EstimationRole).values(role_rows)
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["workspace_id", "role_key"],
            set_={
                c: stmt.excluded[c]
                for c in ("name", "responsibility", "experience_band", "sort_order")
            },
        )
    )
    phase_rows = [
        {
            "workspace_id": workspace_id,
            "phase_key": key,
            "name": name,
            "description": name,
            "sort_order": i,
            "depends_on": deps,
            "default_tasks": tasks,
        }
        for i, (key, name, deps, tasks) in enumerate(PHASES)
    ]
    pstmt = insert(PhaseTemplate).values(phase_rows)
    await session.execute(
        pstmt.on_conflict_do_update(
            index_elements=["workspace_id", "phase_key"],
            set_={
                c: pstmt.excluded[c] for c in ("name", "sort_order", "depends_on", "default_tasks")
            },
        )
    )

    has_approved = await session.scalar(
        select(RateCard.id).where(
            RateCard.workspace_id == workspace_id, RateCard.status == RateCardStatus.APPROVED
        )
    )
    if has_approved is None:
        card_id = await session.scalar(
            insert(RateCard)
            .values(
                id=uuid.uuid4(),
                workspace_id=workspace_id,
                name=SAMPLE_RATE_CARD,
                version_number=1,
                status=RateCardStatus.APPROVED,
                currency="USD",
                effective_from=date(2026, 1, 1),
                notes="SAMPLE / DEMO rates for the demonstration only. Not an AInsurtech price "
                "list; replace with approved commercial rates before real use.",
                is_sample=True,
                created_by=admin_id,
                approved_by=approver_id,
                approved_at=datetime.now(UTC),
                version=1,
            )
            .on_conflict_do_nothing()
            .returning(RateCard.id)
        )
        if card_id is not None:
            await session.execute(
                insert(RateCardLine)
                .values(
                    [
                        {
                            "workspace_id": workspace_id,
                            "rate_card_id": card_id,
                            "role_key": role,
                            "seniority": seniority,
                            "hourly_rate": Decimal(rate),
                        }
                        for role, seniority, rate in SAMPLE_RATES
                    ]
                )
                .on_conflict_do_nothing()
            )
    await session.commit()


async def main() -> int:
    from app.db.session import get_engine, get_sessionmaker
    from app.models.identity import User, Workspace

    async with get_sessionmaker()() as session:
        workspace_id = await session.scalar(
            select(Workspace.id).where(Workspace.slug == "ainsurtech-demo")
        )
        admin = await session.scalar(
            select(User.id).where(User.email == "admin@ainsurtech-demo.example.com")
        )
        approver = await session.scalar(
            select(User.id).where(User.email == "approver@ainsurtech-demo.example.com")
        )
        if workspace_id is None or admin is None or approver is None:
            print("Run `make seed` first", file=sys.stderr)
            return 1
        await seed_estimation(session, workspace_id, admin, approver)
    await get_engine().dispose()
    print("Estimation catalogue and sample rate card ready.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
