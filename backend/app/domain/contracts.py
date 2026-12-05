"""Cross-phase data contracts. Producers and consumers in different modules rely on these shapes.

Changing a contract requires bumping its `schema_version` and updating every producer and
consumer in the same change.

    ExtractedDocument   ingestion (uploads, crawler)      -> knowledge indexing (RAG)
    IndexSourceRequest  ingestion                         -> task `ingestion.index_source`
    RequirementRef      analysis                          -> WBS drafting / estimation
    WbsDraft            WBS drafting (AI or template)     -> deterministic estimator
    EstimateResult      deterministic estimator           -> proposal content
    AnalysisSummary     analysis                          -> proposal authoring
    ProposalContent     proposal authoring                -> renderer, email

Read functions consumed across tracks (signatures fixed; owners fill the bodies):
    app.services.analysis_read.latest_requirements      (owner: RAG/analysis)
    app.services.analysis_read.latest_analysis_summary  (owner: RAG/analysis)
    app.services.estimate_read.latest_estimate          (owner: estimation)
"""

import uuid
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --------------------------------------------------------------------------- ingestion -> RAG


class SourceType(StrEnum):
    WEBSITE = "website"
    PDF = "pdf"
    DOCX = "docx"
    XLSX = "xlsx"
    CSV = "csv"
    PPTX = "pptx"
    TEXT = "text"
    MANUAL_CATALOG = "manual_catalog"


class KnowledgeDomain(StrEnum):
    PROVIDER_CATALOG = "provider_catalog"
    PROSPECT = "prospect"


class BlockKind(StrEnum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"  # `rows` holds the cells; headers are repeated per row group when chunked
    NOTES = "notes"  # speaker notes, comments: shown to reviewers as non-authoritative


class Location(Contract):
    """Citation coordinates. Only the fields relevant to the source type are set."""

    page: int | None = None  # PDF page (1-based)
    slide: int | None = None  # PPTX slide (1-based)
    shape_index: int | None = None
    sheet: str | None = None  # XLSX sheet name
    cell_range: str | None = None  # e.g. "A1:F40"
    row_start: int | None = None
    row_end: int | None = None
    paragraph_index: int | None = None
    table_index: int | None = None
    url: str | None = None  # website page URL
    heading_path: tuple[str, ...] = ()


class Block(Contract):
    kind: BlockKind
    text: str = ""
    headers: tuple[str, ...] = ()  # table header names
    rows: tuple[tuple[str, ...], ...] = ()
    location: Location = Location()
    hidden: bool = False  # hidden sheet/row/cell: never authoritative without review


class ExtractionStatus(StrEnum):
    OK = "ok"
    LOW_TEXT = "low_text"
    OCR_REQUIRED = "ocr_required"  # scanned PDF: never silently indexed as empty
    PARTIAL = "partial"


class ExtractedDocument(Contract):
    """Written by the extractor to object storage as content.json (never sent through Celery)."""

    schema_version: Literal[1] = 1
    workspace_id: uuid.UUID
    prospect_id: uuid.UUID | None  # None only for provider catalogue content
    domain: KnowledgeDomain
    source_type: SourceType
    source_id: uuid.UUID  # documents.id or crawl_pages.id or capability id
    source_revision: int
    title: str | None = None
    url: str | None = None
    filename: str | None = None
    parser_version: str
    status: ExtractionStatus
    coverage: float = Field(ge=0, le=1)  # share of pages/sheets with usable text
    warnings: tuple[str, ...] = ()
    blocks: tuple[Block, ...] = ()


class IndexSourceRequest(Contract):
    """Kwargs of Celery task `ingestion.index_source` (queue `ingestion`)."""

    job_id: uuid.UUID
    workspace_id: uuid.UUID
    prospect_id: uuid.UUID | None
    domain: KnowledgeDomain
    source_type: SourceType
    source_id: uuid.UUID
    source_revision: int
    extracted_object_key: str


INDEX_SOURCE_TASK = "ingestion.index_source"


# --------------------------------------------------------------------------- analysis -> WBS


class RequirementRef(Contract):
    requirement_id: uuid.UUID
    code: str  # e.g. "REQ-007"
    description: str
    category: str
    priority: Literal["must", "should", "could"]
    confidence: float = Field(ge=0, le=1)
    is_inferred: bool
    match_type: str | None = None  # capability-fit match type when known


# --------------------------------------------------------------------------- WBS -> estimator


class Seniority(StrEnum):
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    LEAD = "lead"
    SPECIALIST = "specialist"


class WorkCategory(StrEnum):
    DISCOVERY = "discovery"
    DESIGN = "design"
    CONFIGURATION = "configuration"
    INTEGRATION = "integration"
    MIGRATION = "migration"
    CUSTOM_DEVELOPMENT = "custom_development"
    AI = "ai"
    QA = "qa"
    SECURITY = "security"
    DEVOPS = "devops"
    DELIVERY_MANAGEMENT = "delivery_management"
    TRAINING = "training"


class WbsTask(Contract):
    code: str  # unique within the draft, e.g. "WP2.3"
    name: str
    description: str = ""
    deliverable: str = ""
    acceptance_criteria: str = ""
    phase: str  # phase key, e.g. "core_implementation"
    category: WorkCategory
    role_key: str  # role catalogue key, e.g. "backend_engineer"
    seniority: Seniority
    effort_low_hours: Decimal = Field(ge=0)
    effort_likely_hours: Decimal = Field(ge=0)
    effort_high_hours: Decimal = Field(ge=0)
    depends_on: tuple[str, ...] = ()  # task codes
    requirement_codes: tuple[str, ...] = ()
    uncertainty: Literal["low", "medium", "high"] = "medium"
    rationale: str = ""


class WbsDraft(Contract):
    schema_version: Literal[1] = 1
    source: Literal["ai", "template", "manual"]
    tasks: tuple[WbsTask, ...]
    assumptions: tuple[str, ...] = ()
    exclusions: tuple[str, ...] = ()


# --------------------------------------------------------------------------- estimator -> proposal


class EstimateStatus(StrEnum):
    PRICED = "priced"
    COMMERCIAL_ESTIMATE_PENDING = "commercial_estimate_pending"  # no approved rate card


class RoleLine(Contract):
    role_key: str
    role_name: str
    seniority: Seniority
    headcount: Decimal  # may be fractional for shared roles, e.g. 0.5
    hours: Decimal
    person_days: Decimal
    hourly_rate: Decimal | None  # None when pending
    cost: Decimal | None


class PhasePlan(Contract):
    key: str
    name: str
    start_week: int  # 0-based offset from project start
    end_week: int  # 0-based and inclusive (a one-week phase has start_week == end_week)
    depends_on: tuple[str, ...] = ()
    effort_hours: Decimal
    roles: tuple[str, ...] = ()


class Scenario(Contract):
    name: Literal["low", "base", "high"]
    effort_hours: Decimal
    person_days: Decimal
    duration_weeks: int
    contingency_pct: Decimal  # a fraction: 0.15 means 15 %
    labour_cost: Decimal | None
    third_party_cost: Decimal | None
    contingency_amount: Decimal | None
    discount_amount: Decimal | None
    total: Decimal | None  # before taxes; taxes are stated separately as an assumption


class EstimateResult(Contract):
    schema_version: Literal[1] = 1
    estimator_version: str
    status: EstimateStatus
    currency: str = Field(pattern="^[A-Z]{3}$")
    rate_card_id: uuid.UUID | None
    rate_card_version: str | None
    input_hash: str  # SHA-256 of canonical inputs: same inputs -> same totals
    scenarios: tuple[Scenario, Scenario, Scenario]
    roles: tuple[RoleLine, ...]
    phases: tuple[PhasePlan, ...]
    assumptions: tuple[str, ...]
    exclusions: tuple[str, ...]
    tax_note: str = "Taxes extra and subject to confirmation."


# --------------------------------------------------------------------------- proposal content


class EvidenceRef(Contract):
    evidence_id: uuid.UUID
    label: str  # short human citation, e.g. "RFP.pdf p.3" or "acme.example.com/about"


class Claim(Contract):
    """A material statement backed by evidence, or explicitly an assumption/recommendation."""

    text: str
    basis: Literal["evidence", "assumption", "recommendation"]
    evidence: tuple[EvidenceRef, ...] = ()


class FitRow(Contract):
    requirement: str
    capability: str | None
    match_type: str
    confidence: Literal["high", "medium", "low"]
    note: str = ""
    needs_confirmation: bool = False


class ProposalContent(Contract):
    """Validated proposal JSON (spec stage 7). The renderer reads only this; it never calls AI."""

    schema_version: Literal[1] = 1
    title: str
    prospect_name: str
    proposal_date: str  # ISO date, set by the application
    valid_until: str  # from PROPOSAL_VALIDITY_DAYS, never guessed
    revision_number: int
    demo_label: str = "Demonstration proposal - subject to AInsurtech review and approval"
    executive_summary: tuple[Claim, ...]
    understanding: tuple[Claim, ...]
    pain_points: tuple[Claim, ...] = ()
    objectives: tuple[Claim, ...] = ()
    success_metrics: tuple[str, ...] = ()
    solution_overview: tuple[Claim, ...] = ()
    fit_matrix: tuple[FitRow, ...] = ()
    architecture_components: tuple[str, ...] = ()
    integrations: tuple[str, ...] = ()
    in_scope: tuple[str, ...] = ()
    out_of_scope: tuple[str, ...] = ()
    deliverables: tuple[str, ...] = ()
    estimate: EstimateResult | None = None
    risks: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    next_steps: tuple[str, ...] = ()
    contact_name: str | None = None
    contact_email: str | None = None
    references: tuple[EvidenceRef, ...] = ()


class PurgeSourceRequest(Contract):
    """Kwargs of Celery task `ingestion.purge_source`: deletes a source's chunks and vectors by
    exact filter after its document or page is deleted."""

    job_id: uuid.UUID
    workspace_id: uuid.UUID
    prospect_id: uuid.UUID | None
    source_id: uuid.UUID


PURGE_SOURCE_TASK = "ingestion.purge_source"


# --------------------------------------------------------------------------- analysis -> proposal


class AnalysisSummary(Contract):
    """Validated analysis output used to author proposal content. Every claim has evidence or is
    explicitly an assumption/recommendation."""

    schema_version: Literal[1] = 1
    analysis_run_id: uuid.UUID
    prospect_name: str
    executive_summary: tuple[Claim, ...] = ()
    understanding: tuple[Claim, ...] = ()
    pain_points: tuple[Claim, ...] = ()
    objectives: tuple[Claim, ...] = ()
    success_metrics: tuple[str, ...] = ()
    solution_overview: tuple[Claim, ...] = ()
    fit_matrix: tuple[FitRow, ...] = ()
    architecture_components: tuple[str, ...] = ()
    integrations: tuple[str, ...] = ()
    in_scope: tuple[str, ...] = ()
    out_of_scope: tuple[str, ...] = ()
    deliverables: tuple[str, ...] = ()
    risks: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    references: tuple[EvidenceRef, ...] = ()
