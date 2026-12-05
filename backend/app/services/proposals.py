"""Proposal authoring: creation, immutable revisions, render requests and artifact links."""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, NotFoundError, PreconditionFailedError
from app.core.principal import Principal
from app.domain.contracts import ProposalContent
from app.models.proposals import ArtifactKind, Proposal, ProposalArtifact, ProposalRevision
from app.models.prospects import ProspectStatus
from app.proposals import authoring
from app.providers.storage import DOWNLOAD_URL_SECONDS, get_storage
from app.repositories import proposals as repo
from app.repositories import prospects as prospect_repo
from app.schemas.jobs import JobAccepted
from app.schemas.proposals import (
    ArtifactOut,
    ArtifactSet,
    ProposalCreate,
    ProposalDraftEdit,
    RenderRequest,
)
from app.services import analysis_read, audit, estimate_read, proposal_state
from app.services import jobs as job_service
from app.services import prospects as prospect_service

RENDER_TASK = "documents.render_proposal"
RENDER_QUEUE = "documents"
log = structlog.get_logger("proposals")


class ContentValidationError(AppError):
    status_code = 422
    code = "invalid_proposal_content"


async def get_or_404(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID, *, for_update: bool = False
) -> Proposal:
    proposal = await repo.get_proposal(
        session, principal.workspace_id, proposal_id, for_update=for_update
    )
    if proposal is None:
        # Same response for "does not exist" and "belongs to another workspace".
        raise NotFoundError("Proposal not found")
    return proposal


async def get_detail(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID
) -> tuple[Proposal, ProposalRevision]:
    found = await repo.get_with_current_revision(session, principal.workspace_id, proposal_id)
    if found is None:
        raise NotFoundError("Proposal not found")
    return found


async def get_revision_or_404(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID, number: int
) -> ProposalRevision:
    revision = await repo.get_revision(session, principal.workspace_id, proposal_id, number)
    if revision is None:
        raise NotFoundError("Revision not found")
    return revision


def _revision(
    proposal: Proposal,
    content: ProposalContent,
    principal: Principal,
    *,
    analysis_run_id: uuid.UUID | None,
    change_summary: str | None,
) -> ProposalRevision:
    estimate = content.estimate
    base = next((s for s in estimate.scenarios if s.name == "base"), None) if estimate else None
    return ProposalRevision(
        id=uuid.uuid4(),
        workspace_id=proposal.workspace_id,
        proposal_id=proposal.id,
        number=content.revision_number,
        content=content.model_dump(mode="json"),
        content_hash=authoring.content_hash(content),
        content_schema_version=content.schema_version,
        analysis_run_id=analysis_run_id,
        estimator_version=estimate.estimator_version if estimate else None,
        rate_card_version=estimate.rate_card_version if estimate else None,
        currency=estimate.currency if estimate else None,
        total_base=base.total if base else None,
        change_summary=change_summary,
        created_by=principal.user_id,
    )


async def create_proposal(
    session: AsyncSession, principal: Principal, prospect_id: uuid.UUID, data: ProposalCreate
) -> tuple[Proposal, ProposalRevision]:
    prospect = await prospect_repo.get_prospect(session, principal.workspace_id, prospect_id)
    if prospect is None:
        raise NotFoundError("Prospect not found")
    if prospect.status == ProspectStatus.ARCHIVED:
        raise ConflictError("Archived leads cannot get new proposals", code="prospect_archived")
    summary = await analysis_read.latest_analysis_summary(
        session, principal.workspace_id, prospect_id
    )
    estimate = await estimate_read.latest_estimate(session, principal.workspace_id, prospect_id)
    content = authoring.build_content(
        prospect=authoring.ProspectFacts(
            prospect.company_name, prospect.problem_statement, prospect.industry, prospect.region
        ),
        summary=summary,
        estimate=estimate,
        title=data.title,
        today=datetime.now(UTC).date(),
        validity_days=get_settings().proposal_validity_days,
        revision_number=1,
        contact_name=principal.full_name,
        contact_email=principal.email,
    )
    proposal = Proposal(
        id=uuid.uuid4(),
        workspace_id=principal.workspace_id,
        prospect_id=prospect_id,
        title=content.title,
        current_revision_number=1,
        owner_id=principal.user_id,
    )
    revision = _revision(
        proposal,
        content,
        principal,
        analysis_run_id=summary.analysis_run_id if summary else None,
        change_summary="Created from the latest analysis and estimate",
    )
    session.add_all([proposal, revision])  # flush orders inserts by foreign key
    prospect_service.advance_status(prospect, ProspectStatus.PROPOSAL_IN_PROGRESS)
    audit.record(
        session,
        principal=principal,
        action="proposal.created",
        entity_type="proposal",
        entity_id=proposal.id,
        prospect_id=prospect_id,
        details={
            "revision": 1,
            "content_hash": revision.content_hash,
            "analysis": summary is not None,
            "estimate": estimate is not None,
        },
    )
    await session.commit()
    return proposal, revision


async def edit_draft(
    session: AsyncSession,
    principal: Principal,
    proposal_id: uuid.UUID,
    expected_version: int,
    edit: ProposalDraftEdit,
) -> tuple[Proposal, ProposalRevision]:
    """Applies wording edits as a new immutable revision (same transaction as the approval
    invalidation and the audit row)."""
    proposal = await get_or_404(session, principal, proposal_id, for_update=True)
    if proposal.version != expected_version:
        raise PreconditionFailedError(
            "This proposal was changed by someone else. Reload and retry."
        )
    previous = await repo.get_revision(
        session, principal.workspace_id, proposal_id, proposal.current_revision_number
    )
    if previous is None:  # pragma: no cover - every proposal is created with revision 1
        raise ConflictError("Proposal has no revision", code="proposal_without_revision")
    changes: dict[str, Any] = edit.model_dump(exclude_unset=True, exclude={"change_summary"})
    if not changes:
        raise AppError("No changes were submitted", code="no_changes")
    current = ProposalContent.model_validate(previous.content)
    number = proposal.current_revision_number + 1
    try:
        content = authoring.apply_edit(current, changes, number)
    except authoring.ContentEditError as exc:
        raise ContentValidationError(exc.message) from exc
    if authoring.content_hash(content) == authoring.content_hash(
        current.model_copy(update={"revision_number": number})
    ):
        raise AppError("The edit does not change the proposal", code="no_changes")
    await proposal_state.on_new_revision(session, proposal, previous, principal.user_id)
    revision = _revision(
        proposal,
        content,
        principal,
        analysis_run_id=previous.analysis_run_id,
        change_summary=edit.change_summary or f"Edited: {', '.join(sorted(changes))}"[:500],
    )
    proposal.current_revision_number = number
    proposal.title = content.title
    proposal.updated_at = datetime.now(UTC)  # explicit: no expired server default after commit
    session.add(revision)
    audit.record(
        session,
        principal=principal,
        action="proposal.revised",
        entity_type="proposal",
        entity_id=proposal.id,
        prospect_id=proposal.prospect_id,
        details={
            "revision": number,
            "sections": sorted(changes),
            "content_hash": revision.content_hash,
            "previous_hash": previous.content_hash,
        },
    )
    await session.commit()
    return proposal, revision


async def request_render(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID, data: RenderRequest
) -> JobAccepted:
    """Queues rendering of a revision (current by default). Must not commit (idempotency)."""
    proposal = await get_or_404(session, principal, proposal_id)
    number = data.revision_number or proposal.current_revision_number
    revision = await get_revision_or_404(session, principal, proposal_id, number)
    job = job_service.create_job(
        session,
        workspace_id=principal.workspace_id,
        job_type=repo.RENDER_JOB_TYPE,
        task_name=RENDER_TASK,
        queue=RENDER_QUEUE,
        prospect_id=proposal.prospect_id,
        entity_id=revision.id,
        created_by=principal.user_id,
        payload={"revision_id": str(revision.id)},
        max_retries=2,
    )
    audit.record(
        session,
        principal=principal,
        action="proposal.render_requested",
        entity_type="proposal",
        entity_id=proposal.id,
        prospect_id=proposal.prospect_id,
        details={"revision": number, "job_id": str(job.id)},
    )
    log.info(
        "proposal_render_queued",
        proposal_id=str(proposal.id),
        revision=number,
        job_id=str(job.id),
    )
    return JobAccepted(job_id=job.id, status=job.status)


def _download_name(proposal: Proposal, number: int, kind: ArtifactKind, page: int) -> str | None:
    if kind == ArtifactKind.PREVIEW_PNG:
        return None
    return f"{proposal.title[:80]}-r{number}.{kind.value}"


async def artifact_links(
    session: AsyncSession, principal: Principal, proposal_id: uuid.UUID, number: int | None
) -> ArtifactSet:
    proposal = await get_or_404(session, principal, proposal_id)
    revision = await get_revision_or_404(
        session, principal, proposal_id, number or proposal.current_revision_number
    )
    rows = await repo.list_artifacts(session, principal.workspace_id, revision.id)
    report = await repo.latest_render_result(session, principal.workspace_id, revision.id) or {}
    storage = get_storage()

    async def out(row: ProposalArtifact) -> ArtifactOut:
        url = await storage.presign_get(
            storage.artifacts,
            row.object_key,
            _download_name(proposal, revision.number, row.kind, row.page),
        )
        return ArtifactOut.model_validate(
            {**{c: getattr(row, c) for c in ArtifactOut.model_fields if c != "url"}, "url": url}
        )

    items = list(await asyncio.gather(*(out(r) for r in rows)))
    by_kind = {(a.kind, a.page): a for a in items}
    if items:
        audit.record(
            session,
            principal=principal,
            action="proposal_artifact.issued",
            entity_type="proposal",
            entity_id=proposal.id,
            prospect_id=proposal.prospect_id,
            details={"revision": revision.number, "artifacts": len(items)},
        )
        await session.commit()
    return ArtifactSet(
        revision_id=revision.id,
        revision_number=revision.number,
        content_hash=revision.content_hash,
        pptx=by_kind.get((ArtifactKind.PPTX, 0)),
        pdf=by_kind.get((ArtifactKind.PDF, 0)),
        previews=sorted(
            (a for a in items if a.kind == ArtifactKind.PREVIEW_PNG), key=lambda a: a.page
        ),
        warnings=[str(w) for w in report.get("warnings", [])],
        url_expires_in_seconds=DOWNLOAD_URL_SECONDS,
    )
