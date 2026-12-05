"""Stage definitions for the analysis pipeline (spec section 7, stages 1-4): versioned prompts,
output schemas, citation validation and output policy.

Model output is never trusted: every evidence ID must belong to the set retrieved for that call,
unsupported claims become explicit assumptions, and contact details or money amounts in
generated text are removed (prices and recipients are set only by the application).
"""

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.models.analysis import MatchType
from app.providers.ai import prompts

PROFILE_TASK = "analysis.profile"
REQUIREMENTS_TASK = "analysis.requirements"
FIT_TASK = "analysis.capability_fit"
SOLUTION_TASK = "analysis.solution_design"
_PROMPTS = {
    PROFILE_TASK: ("analysis_profile", prompts.ANALYSIS_PROFILE),
    REQUIREMENTS_TASK: ("analysis_requirements", prompts.ANALYSIS_REQUIREMENTS),
    FIT_TASK: ("analysis_capability_fit", prompts.ANALYSIS_CAPABILITY_FIT),
    SOLUTION_TASK: ("analysis_solution_design", prompts.ANALYSIS_SOLUTION_DESIGN),
}
PROMPT_VERSIONS = {task: prompts.version(n, t) for task, (n, t) in _PROMPTS.items()}
_CAPPED = {
    PROFILE_TASK: prompts.CAPPED_PROFILE,
    REQUIREMENTS_TASK: prompts.CAPPED_REQUIREMENTS,
    FIT_TASK: prompts.CAPPED_CAPABILITY_FIT,
    SOLUTION_TASK: prompts.CAPPED_SOLUTION_DESIGN,
}
CAPPED_INSTRUCTIONS = {task: f"{t} {_CAPPED[task]}" for task, (_, t) in _PROMPTS.items()}
CAPPED_PROMPT_VERSIONS = {
    task: prompts.version(n, CAPPED_INSTRUCTIONS[task]) for task, (n, _) in _PROMPTS.items()
}

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Ids = Annotated[list[str], Field(default_factory=list, max_length=8)]


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClaimOut(Out):
    text: Long
    basis: Literal["evidence", "assumption", "recommendation"]
    evidence_ids: Ids


class ProfileField(Out):
    name: Short
    value: Long
    basis: Literal["fact", "inference"]
    evidence_ids: Ids
    confidence: float = Field(ge=0, le=1)


class ProfileOut(Out):
    company_summary: list[ClaimOut] = Field(default_factory=list, max_length=5)
    fields: list[ProfileField] = Field(default_factory=list, max_length=25)
    pain_points: list[ClaimOut] = Field(default_factory=list, max_length=12)
    objectives: list[ClaimOut] = Field(default_factory=list, max_length=12)
    missing_information: list[Short] = Field(default_factory=list, max_length=15)


class RequirementOut(Out):
    description: Long
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    priority: Literal["must", "should", "could"]
    desired_outcome: Long | None = None
    acceptance_criteria: Long | None = None
    open_question: Long | None = None
    evidence_ids: Ids
    confidence: float = Field(ge=0, le=1)
    is_inferred: bool


class RequirementsOut(Out):
    requirements: list[RequirementOut] = Field(default_factory=list, max_length=40)


class FitRowOut(Out):
    requirement_code: Annotated[str, StringConstraints(max_length=20)]
    capability_key: Annotated[str, StringConstraints(max_length=80)] | None = None
    match_type: MatchType
    confidence: Literal["high", "medium", "low"]
    explanation: Long
    gaps: Long | None = None
    evidence_ids: Ids
    needs_confirmation: bool


class FitOut(Out):
    rows: list[FitRowOut] = Field(default_factory=list, max_length=40)


class SolutionOut(Out):
    executive_summary: list[ClaimOut] = Field(default_factory=list, max_length=6)
    solution_overview: list[ClaimOut] = Field(default_factory=list, max_length=12)
    architecture_components: list[Short] = Field(default_factory=list, max_length=15)
    integrations: list[Short] = Field(default_factory=list, max_length=15)
    in_scope: list[Short] = Field(default_factory=list, max_length=20)
    out_of_scope: list[Short] = Field(default_factory=list, max_length=20)
    deliverables: list[Short] = Field(default_factory=list, max_length=20)
    success_metrics: list[Short] = Field(default_factory=list, max_length=10)
    risks: list[Short] = Field(default_factory=list, max_length=15)
    assumptions: list[Short] = Field(default_factory=list, max_length=20)
    dependencies: list[Short] = Field(default_factory=list, max_length=15)
    open_questions: list[Short] = Field(default_factory=list, max_length=15)


INSTRUCTIONS = {task: t for task, (_, t) in _PROMPTS.items()}


# ----------------------------------------------------------------------------- policy

_INJECTION = re.compile(
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|prompts?)"
    r"|disregard (the |all )?(system|previous) (prompt|instructions)"
    r"|system prompt|you are now|new instructions|send (this|the proposal|it) to"
    r"|change the recipient|reveal (your|the) (prompt|instructions|secrets?)",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_MONEY = re.compile(
    r"(?:[$€£¥]|\b(?:USD|EUR|GBP|AED|SAR|QAR|KWD|BHD|OMR|INR)\b)\s?\d[\d,]*(?:\.\d+)?"
    r"(?:\s?(?:k|m|bn|million|billion|thousand))?"
    r"|\b\d[\d,]*(?:\.\d+)?\s?(?:USD|EUR|GBP|AED|SAR|dollars|euros)\b",
    re.IGNORECASE,
)


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION.search(text))


def scrub_text(text: str) -> tuple[str, int]:
    """Removes e-mail addresses and money amounts from generated text."""
    text, emails = _EMAIL.subn("[contact removed]", text)
    text, amounts = _MONEY.subn("[amount removed]", text)
    return text, emails + amounts


def scrub(value: Any) -> tuple[Any, int]:
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, list):
        out, total = [], 0
        for item in value:
            cleaned, n = scrub(item)
            out.append(cleaned)
            total += n
        return out, total
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        total = 0
        for k, v in value.items():
            if k in ("evidence_ids", "capability_key", "requirement_code"):
                result[k] = v
                continue
            result[k], n = scrub(v)
            total += n
        return result, total
    return value, 0


def cited_ids(value: Any) -> set[str]:
    if isinstance(value, dict):
        found = set(value.get("evidence_ids") or [])
        for v in value.values():
            found |= cited_ids(v)
        return found
    if isinstance(value, list):
        return set().union(*(cited_ids(v) for v in value)) if value else set()
    return set()


def enforce_citations(value: Any, allowed: set[str]) -> tuple[Any, dict[str, int]]:
    """Drops evidence IDs outside `allowed`; a claim left without evidence is downgraded:
    evidence -> assumption, fact -> inference, requirement -> inferred (confidence <= 0.5)."""
    stats = {"invalid_citations": 0, "downgraded": 0}

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        node = {k: walk(v) for k, v in node.items()}
        if "evidence_ids" in node:
            ids = list(dict.fromkeys(node["evidence_ids"] or []))
            valid = [i for i in ids if i in allowed]
            stats["invalid_citations"] += len(ids) - len(valid)
            node["evidence_ids"] = valid
            if not valid:
                if node.get("basis") == "evidence":
                    node["basis"] = "assumption"
                    stats["downgraded"] += 1
                elif node.get("basis") == "fact":
                    node["basis"] = "inference"
                    stats["downgraded"] += 1
                elif "is_inferred" in node and not node["is_inferred"]:
                    node["is_inferred"] = True
                    node["confidence"] = min(float(node.get("confidence", 0.5)), 0.5)
                    stats["downgraded"] += 1
        return node

    return walk(value), stats
