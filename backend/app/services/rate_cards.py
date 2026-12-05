"""Rate cards: draft -> approved -> retired. Approved and retired cards are immutable.

Only one card per workspace is approved at a time: approving a draft retires the previous one in
the same transaction. The four-eyes rule (approver differs from creator) is enforced when
RATE_CARD_REQUIRES_SECOND_APPROVER is true (ADR 0013).
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, NotFoundError, PreconditionFailedError
from app.core.principal import Principal
from app.models.estimation import RateCard, RateCardLine, RateCardStatus
from app.repositories import estimation as repo
from app.schemas.estimation import RateCardCreate, RateCardLineIn, RateCardUpdate
from app.services import audit

ALLOWED: dict[RateCardStatus, frozenset[RateCardStatus]] = {
    RateCardStatus.DRAFT: frozenset({RateCardStatus.APPROVED}),
    RateCardStatus.APPROVED: frozenset({RateCardStatus.RETIRED}),
    RateCardStatus.RETIRED: frozenset(),
}


def transition(card: RateCard, new_status: RateCardStatus, actor_id: uuid.UUID | None) -> None:
    if new_status not in ALLOWED[card.status]:
        raise ConflictError(
            f"Rate card cannot move from {card.status.value} to {new_status.value}",
            code="invalid_rate_card_transition",
        )
    now = datetime.now(UTC)
    if new_status == RateCardStatus.APPROVED:
        card.approved_by, card.approved_at = actor_id, now
    if new_status == RateCardStatus.RETIRED:
        card.retired_at = now
    card.status = new_status


async def get_or_404(
    session: AsyncSession,
    principal: Principal,
    rate_card_id: uuid.UUID,
    *,
    with_lines: bool = True,
    for_update: bool = False,
) -> RateCard:
    card = await repo.get_rate_card(
        session, principal.workspace_id, rate_card_id, with_lines=with_lines, for_update=for_update
    )
    if card is None:
        raise NotFoundError("Rate card not found")
    return card


async def _locked(
    session: AsyncSession, principal: Principal, rate_card_id: uuid.UUID, expected: int
) -> RateCard:
    card = await get_or_404(session, principal, rate_card_id, for_update=True)
    if card.version != expected:
        raise PreconditionFailedError("This rate card was changed by someone else. Reload.")
    return card


async def _lines(
    session: AsyncSession, card: RateCard, lines: list[RateCardLineIn]
) -> list[RateCardLine]:
    keys = [(line.role_key, line.seniority) for line in lines]
    if len(set(keys)) != len(keys):
        raise AppError("Each role and seniority can appear once", code="duplicate_rate_line")
    known = await repo.known_role_keys(session, card.workspace_id)
    unknown = sorted({line.role_key for line in lines} - known)
    if unknown:
        raise AppError(f"Unknown roles: {', '.join(unknown)}", code="unknown_role")
    return [
        RateCardLine(
            workspace_id=card.workspace_id,
            rate_card_id=card.id,
            role_key=line.role_key,
            seniority=line.seniority,
            hourly_rate=line.hourly_rate,
        )
        for line in lines
    ]


async def create(session: AsyncSession, principal: Principal, data: RateCardCreate) -> RateCard:
    card = RateCard(
        id=uuid.uuid4(),
        workspace_id=principal.workspace_id,
        name=data.name,
        version_number=await repo.next_rate_card_version(
            session, principal.workspace_id, data.name
        ),
        status=RateCardStatus.DRAFT,
        currency=data.currency,
        effective_from=data.effective_from,
        notes=data.notes,
        created_by=principal.user_id,
    )
    card.lines = await _lines(session, card, data.lines)
    session.add(card)
    audit.record(
        session,
        principal=principal,
        action="rate_card.created",
        entity_type="rate_card",
        entity_id=card.id,
        details={"lines": len(data.lines), "currency": data.currency},
    )
    await session.commit()
    return card


async def update(
    session: AsyncSession,
    principal: Principal,
    rate_card_id: uuid.UUID,
    expected: int,
    data: RateCardUpdate,
) -> RateCard:
    card = await _locked(session, principal, rate_card_id, expected)
    if card.status != RateCardStatus.DRAFT:
        raise ConflictError("Only draft rate cards can be edited", code="rate_card_not_draft")
    changes = data.model_dump(exclude_unset=True)
    lines = changes.pop("lines", None)
    if "name" in changes and changes["name"] != card.name:
        changes["version_number"] = await repo.next_rate_card_version(
            session, principal.workspace_id, changes["name"]
        )
    for field, value in changes.items():
        setattr(card, field, value)
    if lines is not None and data.lines is not None:
        new_lines = await _lines(session, card, data.lines)
        card.lines.clear()
        await session.flush()  # delete old lines first: the same (role, seniority) may return
        card.lines.extend(new_lines)
    card.updated_at = datetime.now(UTC)  # always bumps the version for the ETag
    audit.record(
        session,
        principal=principal,
        action="rate_card.updated",
        entity_type="rate_card",
        entity_id=card.id,
        details={"fields": sorted([*changes, *(["lines"] if lines is not None else [])])},
    )
    await session.commit()
    return card


async def approve(
    session: AsyncSession, principal: Principal, rate_card_id: uuid.UUID, expected: int
) -> RateCard:
    card = await _locked(session, principal, rate_card_id, expected)
    if card.status != RateCardStatus.DRAFT:
        raise ConflictError("Only draft rate cards can be approved", code="rate_card_not_draft")
    if not card.lines:
        raise AppError("A rate card needs at least one rate", code="rate_card_empty")
    if get_settings().rate_card_requires_second_approver and card.created_by == principal.user_id:
        raise ConflictError(
            "A different person must approve this rate card", code="same_person_approval"
        )
    previous = await repo.get_approved_rate_card(session, principal.workspace_id, with_lines=False)
    if previous is not None:
        transition(previous, RateCardStatus.RETIRED, principal.user_id)
        await session.flush()  # free the one-approved-card slot before approving
        audit.record(
            session,
            principal=principal,
            action="rate_card.retired",
            entity_type="rate_card",
            entity_id=previous.id,
            details={"replaced_by": str(card.id)},
        )
    transition(card, RateCardStatus.APPROVED, principal.user_id)
    audit.record(
        session,
        principal=principal,
        action="rate_card.approved",
        entity_type="rate_card",
        entity_id=card.id,
        details={"version": card.version_label},
    )
    await session.commit()
    return card


async def retire(
    session: AsyncSession, principal: Principal, rate_card_id: uuid.UUID, expected: int
) -> RateCard:
    card = await _locked(session, principal, rate_card_id, expected)
    transition(card, RateCardStatus.RETIRED, principal.user_id)
    audit.record(
        session,
        principal=principal,
        action="rate_card.retired",
        entity_type="rate_card",
        entity_id=card.id,
    )
    await session.commit()
    return card


async def new_version(
    session: AsyncSession, principal: Principal, rate_card_id: uuid.UUID
) -> RateCard:
    """Copies any card into a new draft with the next version number."""
    source = await get_or_404(session, principal, rate_card_id)
    card = RateCard(
        id=uuid.uuid4(),
        workspace_id=principal.workspace_id,
        name=source.name,
        version_number=await repo.next_rate_card_version(
            session, principal.workspace_id, source.name
        ),
        status=RateCardStatus.DRAFT,
        currency=source.currency,
        effective_from=source.effective_from,
        notes=source.notes,
        is_sample=source.is_sample,
        created_by=principal.user_id,
    )
    card.lines = [
        RateCardLine(
            workspace_id=card.workspace_id,
            rate_card_id=card.id,
            role_key=line.role_key,
            seniority=line.seniority,
            hourly_rate=line.hourly_rate,
        )
        for line in source.lines
    ]
    session.add(card)
    audit.record(
        session,
        principal=principal,
        action="rate_card.created",
        entity_type="rate_card",
        entity_id=card.id,
        details={"copied_from": str(source.id)},
    )
    await session.commit()
    return card


async def delete_draft(
    session: AsyncSession, principal: Principal, rate_card_id: uuid.UUID, expected: int
) -> None:
    card = await _locked(session, principal, rate_card_id, expected)
    if card.status != RateCardStatus.DRAFT:
        raise ConflictError("Only draft rate cards can be deleted", code="rate_card_not_draft")
    await session.delete(card)
    audit.record(
        session,
        principal=principal,
        action="rate_card.deleted",
        entity_type="rate_card",
        entity_id=card.id,
        details={"version": card.version_label},
    )
    await session.commit()
