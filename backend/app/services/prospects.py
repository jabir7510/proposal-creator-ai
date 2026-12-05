import uuid
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ConflictError, NotFoundError, PreconditionFailedError
from app.core.principal import Principal
from app.models.prospects import (
    MANUAL_STATUSES,
    ConsentStatus,
    LeadSource,
    Prospect,
    ProspectContact,
    ProspectStatus,
)
from app.repositories import identity as identity_repo
from app.repositories import prospects as repo
from app.schemas.prospects import ContactIn, ContactUpdate, ProspectCreate, ProspectUpdate
from app.services import audit


def _contact(workspace_id: uuid.UUID, prospect_id: uuid.UUID, data: ContactIn) -> ProspectContact:
    return ProspectContact(
        id=uuid.uuid4(),  # needed before flush for the audit row
        workspace_id=workspace_id,
        prospect_id=prospect_id,
        name=data.name,
        email=data.email,
        normalized_email=data.email.lower(),
        title=data.title,
        phone=data.phone,
        is_primary=data.is_primary,
    )


async def get_or_404(
    session: AsyncSession, principal: Principal, prospect_id: uuid.UUID, **kwargs: bool
) -> Prospect:
    prospect = await repo.get_prospect(session, principal.workspace_id, prospect_id, **kwargs)
    if prospect is None:
        # Same response for "does not exist" and "belongs to another workspace".
        raise NotFoundError("Prospect not found")
    return prospect


def _check_contacts(contacts: list[ContactIn]) -> None:
    emails = [c.email for c in contacts]
    if len(set(emails)) != len(emails):
        raise AppError("Contact emails must be unique", code="duplicate_contact")
    if sum(c.is_primary for c in contacts) > 1:
        raise AppError("Only one contact can be primary", code="multiple_primary_contacts")


async def create_prospect(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    data: ProspectCreate,
    lead_source: LeadSource,
    principal: Principal | None,
    actor_type: str | None = None,
) -> Prospect:
    _check_contacts(data.contacts)
    contacts = list(data.contacts)
    if contacts and not any(c.is_primary for c in contacts):
        contacts[0] = contacts[0].model_copy(update={"is_primary": True})
    prospect = Prospect(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        company_name=data.company_name,
        website=data.website,
        industry=data.industry,
        region=data.region,
        problem_statement=data.problem_statement,
        lead_source=lead_source,
        consent_status=data.consent_status,
        consent_source=data.consent_source,
        consent_recorded_at=(
            datetime.now(UTC) if data.consent_status != ConsentStatus.UNKNOWN else None
        ),
        owner_id=principal.user_id if principal else None,
    )
    prospect.contacts = [_contact(workspace_id, prospect.id, c) for c in contacts]
    session.add(prospect)
    audit.record(
        session,
        principal=principal,
        workspace_id=workspace_id,
        actor_type=actor_type,
        action="prospect.created",
        entity_type="prospect",
        entity_id=prospect.id,
        prospect_id=prospect.id,
        details={"lead_source": lead_source.value, "contacts": len(contacts)},
    )
    await session.commit()
    return prospect


async def update_prospect(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    expected_version: int,
    data: ProspectUpdate,
) -> Prospect:
    prospect = await get_or_404(session, principal, prospect_id, for_update=True)
    if prospect.version != expected_version:
        raise PreconditionFailedError("This lead was changed by someone else. Reload and retry.")
    changes = data.model_dump(exclude_unset=True)
    if "status" in changes and changes["status"] not in MANUAL_STATUSES:
        raise AppError("This status is set by the workflow", code="status_not_editable")
    if changes.get("owner_id") is not None:
        owner = await identity_repo.get_membership(
            session, principal.workspace_id, changes["owner_id"]
        )
        if owner is None:
            raise AppError("Owner must be a workspace member", code="invalid_owner")
    if "consent_status" in changes and changes["consent_status"] != prospect.consent_status:
        prospect.consent_recorded_at = datetime.now(UTC)
    for field, value in changes.items():
        setattr(prospect, field, value)
    audit.record(
        session,
        principal=principal,
        action="prospect.updated",
        entity_type="prospect",
        entity_id=prospect.id,
        prospect_id=prospect.id,
        details={"fields": sorted(changes)},
    )
    await session.commit()
    return prospect


async def add_contact(
    session: AsyncSession, principal: Principal, prospect_id: uuid.UUID, data: ContactIn
) -> ProspectContact:
    await get_or_404(session, principal, prospect_id, for_update=True)
    if data.is_primary:
        await _clear_primary(session, prospect_id)
    contact = _contact(principal.workspace_id, prospect_id, data)
    session.add(contact)
    audit.record(
        session,
        principal=principal,
        action="contact.created",
        entity_type="prospect_contact",
        entity_id=contact.id,
        prospect_id=prospect_id,
    )
    await _commit_contact(session)
    return contact


async def update_contact(
    session: AsyncSession,
    principal: Principal,
    prospect_id: uuid.UUID,
    contact_id: uuid.UUID,
    data: ContactUpdate,
) -> ProspectContact:
    await get_or_404(session, principal, prospect_id, for_update=True)
    contact = await repo.get_contact(session, principal.workspace_id, prospect_id, contact_id)
    if contact is None:
        raise NotFoundError("Contact not found")
    changes = data.model_dump(exclude_unset=True)
    if changes.get("is_primary"):
        await _clear_primary(session, prospect_id)
    if "email" in changes:
        changes["normalized_email"] = changes["email"].lower()
    for field, value in changes.items():
        setattr(contact, field, value)
    audit.record(
        session,
        principal=principal,
        action="contact.updated",
        entity_type="prospect_contact",
        entity_id=contact.id,
        prospect_id=prospect_id,
        details={"fields": sorted(changes)},
    )
    await _commit_contact(session)
    return contact


async def _clear_primary(session: AsyncSession, prospect_id: uuid.UUID) -> None:
    await session.execute(
        update(ProspectContact)
        .where(ProspectContact.prospect_id == prospect_id, ProspectContact.is_primary.is_(True))
        .values(is_primary=False)
    )


async def _commit_contact(session: AsyncSession) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("A contact with this email already exists for this lead") from exc


# Automatic pipeline progress: a lead only moves forward, never out of a closed or archived state.
_PIPELINE = (
    ProspectStatus.NEW,
    ProspectStatus.QUALIFIED,
    ProspectStatus.IN_ANALYSIS,
    ProspectStatus.ANALYSIS_READY,
    ProspectStatus.PROPOSAL_IN_PROGRESS,
    ProspectStatus.PROPOSAL_SENT,
)


def advance_status(prospect: Prospect, target: ProspectStatus) -> bool:
    """Moves the lead forward to `target` when it is earlier in the pipeline. Returns True if
    changed. Closed, archived or later leads are left as they are."""
    if prospect.status not in _PIPELINE or target not in _PIPELINE:
        return False
    if _PIPELINE.index(prospect.status) >= _PIPELINE.index(target):
        return False
    prospect.status = target
    return True
