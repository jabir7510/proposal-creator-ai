import asyncio
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query

from app.api.deps import CurrentPrincipal, LimiterDep, SessionDep, SettingsDep, require
from app.core.errors import PermissionDeniedError
from app.core.permissions import Permission
from app.core.principal import Principal
from app.models.proposals import ApprovalDecision, ArtifactKind, ProposalStatus
from app.providers.storage import DOWNLOAD_URL_SECONDS, get_storage
from app.repositories import approval as repo
from app.repositories.pagination import split_page
from app.schemas.approval import (
    ApprovalEventOut,
    ApprovalView,
    DecisionIn,
    EmailDeliveryOut,
    EmailDraftIn,
    EmailSendAccepted,
    PdfLink,
    PreviewLink,
    ProposalBrief,
    ReviewResolutionIn,
    RevisionBrief,
)
from app.schemas.common import Page
from app.services import approval as service
from app.services import email as email_service
from app.services.rate_limit import enforce

router = APIRouter(tags=["approval"])
Reader = Annotated[Principal, Depends(require(Permission.PROPOSAL_READ))]
Submitter = Annotated[Principal, Depends(require(Permission.PROPOSAL_SUBMIT))]
Approver = Annotated[Principal, Depends(require(Permission.PROPOSAL_APPROVE))]
Sender = Annotated[Principal, Depends(require(Permission.PROPOSAL_SEND))]
_BOUND = (ApprovalDecision.SUBMITTED, ApprovalDecision.APPROVED)


@router.get("/proposals/{proposal_id}/approval", response_model=ApprovalView)
async def get_approval(
    proposal_id: uuid.UUID, principal: Reader, session: SessionDep, settings: SettingsDep
) -> ApprovalView:
    proposal = await service.load_proposal(session, principal, proposal_id)
    ws = principal.workspace_id
    revision = await repo.current_revision(session, proposal)
    artifacts = await repo.revision_artifacts(session, ws, revision.id) if revision else []
    history = await repo.history(session, ws, proposal.id)
    email = await repo.open_delivery(session, ws, proposal.id) or await repo.latest_delivery(
        session, ws, proposal.id
    )
    await session.commit()  # no transaction held while presigning

    storage = get_storage()
    pdf = next((a for a in artifacts if a.kind == ArtifactKind.PDF), None)
    pages = [a for a in artifacts if a.kind == ArtifactKind.PREVIEW_PNG]
    name = f"{proposal.title}-r{revision.number}.pdf" if revision else None
    urls = await asyncio.gather(
        *(storage.presign_get(storage.artifacts, a.object_key) for a in pages),
        *([storage.presign_get(storage.artifacts, pdf.object_key, name)] if pdf else []),
    )
    events = [
        ApprovalEventOut.model_validate(e).model_copy(update={"actor_name": n}) for e, n in history
    ]
    latest = events[0] if events else None
    binding = (
        latest
        if latest
        and revision
        and latest.revision_id == revision.id
        and latest.decision in _BOUND
        and proposal.status
        in (ProposalStatus.APPROVAL_PENDING, ProposalStatus.APPROVED, ProposalStatus.SENT)
        else None
    )
    return ApprovalView(
        proposal=ProposalBrief.model_validate(proposal),
        revision=RevisionBrief.model_validate(revision) if revision else None,
        pdf=PdfLink(
            sha256=pdf.sha256,
            size_bytes=pdf.size_bytes,
            url=urls[-1],
            url_expires_in_seconds=DOWNLOAD_URL_SECONDS,
        )
        if pdf
        else None,
        previews=[PreviewLink(page=a.page, url=u) for a, u in zip(pages, urls, strict=False)],
        binding=binding,
        history=events,
        email=EmailDeliveryOut.model_validate(email) if email else None,
        email_send_enabled=settings.email_send_enabled,
        approval_requires_second_person=(
            settings.approval_requires_second_person and not principal.is_super_admin
        ),
    )


@router.post("/proposals/{proposal_id}/submit", response_model=ApprovalEventOut)
async def submit(
    proposal_id: uuid.UUID, body: DecisionIn, principal: Submitter, session: SessionDep
) -> ApprovalEventOut:
    return ApprovalEventOut.model_validate(
        await service.submit(session, principal, proposal_id, body.comment)
    )


@router.post("/proposals/{proposal_id}/approve", response_model=ApprovalEventOut)
async def approve(
    proposal_id: uuid.UUID, body: DecisionIn, principal: Approver, session: SessionDep
) -> ApprovalEventOut:
    return ApprovalEventOut.model_validate(
        await service.approve(session, principal, proposal_id, body.comment)
    )


@router.post("/proposals/{proposal_id}/reject", response_model=ApprovalEventOut)
async def reject(
    proposal_id: uuid.UUID, body: DecisionIn, principal: Approver, session: SessionDep
) -> ApprovalEventOut:
    return ApprovalEventOut.model_validate(
        await service.reject(session, principal, proposal_id, body.comment)
    )


@router.put("/proposals/{proposal_id}/email-draft", response_model=EmailDeliveryOut)
async def save_email_draft(
    proposal_id: uuid.UUID, body: EmailDraftIn, principal: Submitter, session: SessionDep
) -> EmailDeliveryOut:
    return EmailDeliveryOut.model_validate(
        await email_service.save_draft(session, principal, proposal_id, body)
    )


@router.get("/proposals/{proposal_id}/email-deliveries", response_model=Page[EmailDeliveryOut])
async def list_email_deliveries(
    proposal_id: uuid.UUID,
    principal: Reader,
    session: SessionDep,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> Page[EmailDeliveryOut]:
    await service.load_proposal(session, principal, proposal_id)
    rows = await repo.list_deliveries(session, principal.workspace_id, proposal_id, cursor, limit)
    items, next_cursor = split_page(rows, limit)
    return Page(items=[EmailDeliveryOut.model_validate(d) for d in items], next_cursor=next_cursor)


@router.get(
    "/proposals/{proposal_id}/email-deliveries/{delivery_id}", response_model=EmailDeliveryOut
)
async def get_email_delivery(
    proposal_id: uuid.UUID, delivery_id: uuid.UUID, principal: Reader, session: SessionDep
) -> EmailDeliveryOut:
    return EmailDeliveryOut.model_validate(
        await email_service.get_delivery_or_404(session, principal, proposal_id, delivery_id)
    )


@router.post(
    "/proposals/{proposal_id}/email-deliveries/{delivery_id}/send",
    response_model=EmailSendAccepted,
    status_code=202,
)
async def send_email(
    proposal_id: uuid.UUID,
    delivery_id: uuid.UUID,
    principal: Sender,
    session: SessionDep,
    limiter: LimiterDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> EmailSendAccepted:
    # Per approver and per workspace: one compromised account cannot mass-send.
    await enforce(limiter, f"send:user:{principal.user_id}", limit=20, window_seconds=3600)
    await enforce(limiter, f"send:ws:{principal.workspace_id}", limit=100, window_seconds=3600)
    return await email_service.request_send(
        session, principal, proposal_id, delivery_id, idempotency_key
    )


@router.post(
    "/proposals/{proposal_id}/email-deliveries/{delivery_id}/cancel",
    response_model=EmailDeliveryOut,
)
async def cancel_email(
    proposal_id: uuid.UUID, delivery_id: uuid.UUID, principal: CurrentPrincipal, session: SessionDep
) -> EmailDeliveryOut:
    if not (principal.can(Permission.PROPOSAL_SUBMIT) or principal.can(Permission.PROPOSAL_SEND)):
        raise PermissionDeniedError("You do not have permission for this action")
    return EmailDeliveryOut.model_validate(
        await email_service.cancel(session, principal, proposal_id, delivery_id)
    )


@router.post(
    "/proposals/{proposal_id}/email-deliveries/{delivery_id}/resolve-review",
    response_model=EmailDeliveryOut,
)
async def resolve_email_review(
    proposal_id: uuid.UUID,
    delivery_id: uuid.UUID,
    body: ReviewResolutionIn,
    principal: Sender,
    session: SessionDep,
) -> EmailDeliveryOut:
    """Records the confirmed outcome of an email whose delivery was uncertain."""
    return EmailDeliveryOut.model_validate(
        await email_service.resolve_review(
            session, principal, proposal_id, delivery_id, body.delivered, body.note
        )
    )
