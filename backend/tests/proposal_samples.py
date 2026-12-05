"""Synthetic proposal inputs for renderer and authoring tests (fictional prospect, no real data)."""

import uuid
from datetime import date
from decimal import Decimal

import pymupdf

from app.domain.contracts import (
    AnalysisSummary,
    Claim,
    EstimateResult,
    EstimateStatus,
    EvidenceRef,
    FitRow,
    PhasePlan,
    ProposalContent,
    RoleLine,
    Scenario,
    Seniority,
)
from app.proposals.authoring import ProspectFacts, build_content

RUN_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
EV = [uuid.UUID(f"00000000-0000-4000-8000-0000000001{n:02d}") for n in range(40)]
FACTS = ProspectFacts(
    company_name="Northwind Mutual Insurance (fictional)",
    problem_statement="Legacy policy administration slows product launches.",
    industry="General insurance",
    region="GCC",
)


def estimate(
    priced: bool = False, phases: int = 5, roles: int = 6, currency: str = "USD"
) -> EstimateResult:
    def scenario(name: str, hours: str, weeks: int, total: str | None) -> Scenario:
        return Scenario(
            name=name,
            effort_hours=Decimal(hours),
            person_days=Decimal(hours) / 8,
            duration_weeks=weeks,
            contingency_pct=Decimal("0.15"),
            labour_cost=Decimal(total) if total else None,
            third_party_cost=Decimal("0") if total else None,
            contingency_amount=Decimal("0") if total else None,
            discount_amount=Decimal("0") if total else None,
            total=Decimal(total) if total else None,
        )

    return EstimateResult(
        estimator_version="estimator-1.0.0",
        status=EstimateStatus.PRICED if priced else EstimateStatus.COMMERCIAL_ESTIMATE_PENDING,
        currency=currency,
        rate_card_id=uuid.UUID(int=7) if priced else None,
        rate_card_version="2026.1" if priced else None,
        input_hash="a" * 64,
        scenarios=(
            scenario("low", "1840", 14, "184000.00" if priced else None),
            scenario("base", "2300", 18, "241500.00" if priced else None),
            scenario("high", "3100", 24, "335250.50" if priced else None),
        ),
        roles=tuple(
            RoleLine(
                role_key=f"role_{n}",
                role_name=[
                    "Delivery manager",
                    "Solution architect",
                    "Backend engineer",
                    "Business analyst",
                    "QA engineer",
                    "DevOps engineer",
                    "Data migration specialist",
                    "Actuarial consultant",
                ][n % 8]
                + (f" {n // 8 + 1}" if n >= 8 else ""),
                seniority=list(Seniority)[n % 5],
                headcount=Decimal("0.5") if n % 3 == 0 else Decimal("1"),
                hours=Decimal(200 + n * 40),
                person_days=Decimal(25 + n * 5),
                hourly_rate=Decimal("95.00") if priced else None,
                cost=Decimal(19000 + n * 3800) if priced else None,
            )
            for n in range(roles)
        ),
        phases=tuple(
            PhasePlan(
                key=f"phase_{n}",
                name=[
                    "Discovery and design",
                    "Core configuration",
                    "Integrations",
                    "Data migration",
                    "Testing and acceptance",
                    "Go-live and hypercare",
                    "Training",
                    "Optimisation",
                    "Reporting",
                    "Handover",
                    "Security review",
                    "Closure",
                ][n % 12],
                start_week=n * 3,
                end_week=n * 3 + 4,
                effort_hours=Decimal(300 + n * 25),
                roles=("role_0",),
            )
            for n in range(phases)
        ),
        assumptions=("Client provides test environments within two weeks of kick-off.",),
        exclusions=("Hardware and third-party licence costs.",),
    )


def summary(scale: int = 1) -> AnalysisSummary:
    long = (
        "The prospect operates several disconnected policy, claims and finance systems, which "
        "forces manual reconciliation at every month end and delays regulatory reporting. "
    )

    def ev(n: int) -> EvidenceRef:
        return EvidenceRef(evidence_id=EV[n % 40], label=f"RFP.pdf p.{n % 40 + 1}")

    return AnalysisSummary(
        analysis_run_id=RUN_ID,
        prospect_name=FACTS.company_name,
        executive_summary=tuple(
            Claim(text=(long * (1 if n else scale))[:-1], basis="evidence", evidence=(ev(n),))
            for n in range(3 * scale)
        ),
        understanding=tuple(
            Claim(text=f"Observation {n}: " + long.strip(), basis="evidence", evidence=(ev(n + 3),))
            for n in range(3 * scale)
        ),
        pain_points=tuple(
            Claim(text=f"Pain point {n}: manual steps in claims intake.", basis="assumption")
            for n in range(3 * scale)
        ),
        objectives=tuple(
            Claim(text=f"Objective {n}: launch products faster.", basis="recommendation")
            for n in range(2 * scale)
        ),
        success_metrics=tuple(f"Metric {n}: time to quote under one day" for n in range(2 * scale)),
        solution_overview=tuple(
            Claim(
                text="Implement a configurable core insurance platform with open APIs. " * scale,
                basis="recommendation",
            )
            for _ in range(3)
        ),
        fit_matrix=tuple(
            FitRow(
                requirement=f"REQ-{n:03d} Policy administration for motor and property lines",
                capability="iCOR" if n % 3 else None,
                match_type="configuration" if n % 2 else "gap",
                confidence=("high", "medium", "low")[n % 3],
                note="Confirm product rules" if n % 2 else "",
                needs_confirmation=n % 4 == 0,
            )
            for n in range(6 * scale)
        ),
        architecture_components=tuple(f"Component {n}" for n in range(4 * scale)),
        integrations=tuple(f"Integration {n}" for n in range(2 * scale)),
        in_scope=tuple(f"In-scope item {n}: policy administration" for n in range(4 * scale)),
        out_of_scope=tuple(f"Out-of-scope item {n}" for n in range(2 * scale)),
        deliverables=tuple(f"Deliverable {n}" for n in range(3 * scale)),
        risks=tuple(f"Risk {n}: data quality in legacy systems" for n in range(3 * scale)),
        assumptions=tuple(f"Assumption {n}" for n in range(3 * scale)),
        dependencies=tuple(f"Dependency {n}" for n in range(2 * scale)),
        open_questions=tuple(f"Open question {n}?" for n in range(2 * scale)),
        references=tuple(ev(n) for n in range(6 * scale)),
    )


def content(
    scale: int = 1, priced: bool = False, with_estimate: bool = True, with_summary: bool = True
) -> ProposalContent:
    est = None
    if with_estimate:
        est = estimate(priced=priced, phases=5 * scale, roles=6 * scale)
    return build_content(
        prospect=FACTS,
        summary=summary(scale) if with_summary else None,
        estimate=est,
        title=None,
        today=date(2026, 12, 5),
        validity_days=30,
        revision_number=1,
        contact_name="Sales Person",
        contact_email="sales@example.test",
    )


def fake_pdf(pages: int) -> bytes:
    """A PDF with one 16:9 page per slide, standing in for LibreOffice output."""
    doc = pymupdf.open()  # type: ignore[no-untyped-call]
    for n in range(pages):
        page = doc.new_page(width=960, height=540)
        page.insert_text((72, 72), f"Slide {n + 1}")
    data: bytes = doc.tobytes()  # type: ignore[no-untyped-call]
    return data
