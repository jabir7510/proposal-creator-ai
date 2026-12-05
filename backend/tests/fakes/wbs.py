"""Deterministic WBS generator for the test AI provider."""

import hashlib
from decimal import Decimal
from typing import Any

from app.domain.contracts import Seniority, WorkCategory
from app.providers.ai.base import StructuredRequest
from app.services.wbs_drafting import WBS_TASK
from tests.fakes.ai import register_fake

_CATEGORY_RULES: tuple[tuple[tuple[str, ...], WorkCategory, str, str], ...] = (
    (("integrat", "api", "interface"), WorkCategory.INTEGRATION, "integrations_migration",
     "backend_engineer"),
    (("migrat", "data", "report"), WorkCategory.MIGRATION, "integrations_migration",
     "backend_engineer"),
    (("ai", "ml", "model", "rag", "analytics"), WorkCategory.AI, "ai_specialist",
     "ai_ml_engineer"),
    (("ui", "ux", "frontend", "portal", "dashboard", "user"), WorkCategory.CUSTOM_DEVELOPMENT,
     "core_implementation", "frontend_engineer"),
    (("security", "compliance", "regulat", "privacy"), WorkCategory.SECURITY, "qa_security",
     "devops_engineer"),
    (("config", "workflow", "rule"), WorkCategory.CONFIGURATION, "core_implementation",
     "backend_engineer"),
)  # fmt: skip


def _pick(keys: list[str], wanted: str) -> str:
    return wanted if wanted in keys else keys[0]


def _effort(seed: str) -> tuple[Decimal, Decimal, Decimal]:
    n = int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16)
    likely = Decimal(8 * (2 + n % 6))  # 16..56 h
    return (likely * Decimal("0.75")).quantize(Decimal(1)), likely, likely * Decimal("1.5")


@register_fake(WBS_TASK)
def fake_wbs(request: StructuredRequest) -> dict[str, Any]:
    """Deterministic WBS from the requirement codes and categories (proves the pipeline only)."""
    ctx = request.context
    roles = [str(r["role_key"]) for r in ctx["roles"]]  # type: ignore[attr-defined]
    phases = [str(p["phase_key"]) for p in ctx["phases"]]  # type: ignore[attr-defined]
    reqs = sorted(ctx["requirements"], key=lambda r: r["code"])  # type: ignore[call-overload]

    def task(code: str, name: str, phase: str, cat: WorkCategory, role: str, deps: list[str],
             seed: str, reqs_: list[str] | None = None) -> dict[str, Any]:  # fmt: skip
        low, likely, high = _effort(seed)
        return {
            "code": code,
            "name": name[:200],
            "description": f"{name}.",
            "deliverable": f"{name} completed and reviewed",
            "acceptance_criteria": "Reviewed and accepted by the prospect's product owner.",
            "phase": _pick(phases, phase),
            "category": cat.value,
            "role_key": _pick(roles, role),
            "seniority": Seniority.SENIOR.value,
            "effort_low_hours": str(low),
            "effort_likely_hours": str(likely),
            "effort_high_hours": str(high),
            "depends_on": deps,
            "requirement_codes": reqs_ or [],
            "uncertainty": "medium",
            "rationale": "Fake AI estimate derived from a hash of the requirement (demo only).",
        }

    tasks = [
        task("D1", "Discovery and requirement validation", "discovery", WorkCategory.DISCOVERY,
             "business_analyst", [], "D1"),
        task("A1", "Solution architecture", "architecture_design", WorkCategory.DESIGN,
             "solution_architect", ["D1"], "A1"),
    ]  # fmt: skip
    build_codes = []
    for i, req in enumerate(reqs, start=1):
        text = f"{req['code']} {req['category']}".lower()
        cat, phase, role = (
            WorkCategory.CUSTOM_DEVELOPMENT,
            "core_implementation",
            "backend_engineer",
        )
        for words, rule_cat, rule_phase, rule_role in _CATEGORY_RULES:
            if any(w in text for w in words):
                cat, phase, role = rule_cat, rule_phase, rule_role
                break
        code = f"B{i}"
        build_codes.append(code)
        tasks.append(
            task(code, f"Deliver {req['code']} ({req['category']})", phase, cat, role, ["A1"],
                 str(req["code"]), [str(req["code"])])
        )  # fmt: skip
    tasks += [
        task("Q1", "System, integration and security testing", "qa_security", WorkCategory.QA,
             "qa_engineer", build_codes or ["A1"], "Q1"),
        task("R1", "UAT support, training and release", "uat_release", WorkCategory.TRAINING,
             "business_analyst", ["Q1"], "R1"),
        task("M1", "Delivery management", "discovery", WorkCategory.DELIVERY_MANAGEMENT,
             "project_manager", ["D1"], "M1"),
    ]  # fmt: skip
    return {
        "source": "ai",
        "tasks": tasks,
        "assumptions": ["Fake AI output: proves pipeline behaviour, not model quality."],
        "exclusions": [],
    }
