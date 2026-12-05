"""Scripted lead-intake chat. Deterministic: no model is involved in collecting lead data."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, NotFoundError
from app.core.security import hash_token, new_opaque_token, tokens_match
from app.domain.validation import clean_text, normalize_email, normalize_website
from app.models.prospects import ConsentStatus, ConversationStatus, LeadConversation, LeadSource
from app.repositories import identity as identity_repo
from app.schemas.prospects import ContactIn, ProspectCreate
from app.services import prospects as prospect_service

SESSION_TTL = timedelta(hours=1)
SKIP = {"skip", "none", "n/a", "-"}


def _required(limit: int, minimum: int = 2, multiline: bool = False) -> Callable[[str], str]:
    def check(value: str) -> str:
        cleaned = clean_text(value, max_length=limit, multiline=multiline)
        if len(cleaned) < minimum:
            raise ValueError(f"Please enter at least {minimum} characters.")
        return cleaned

    return check


def _optional(inner: Callable[[str], str]) -> Callable[[str], str]:
    def check(value: str) -> str:
        return "" if value.strip().lower() in SKIP else inner(value)

    return check


def _consent(value: str) -> str:
    answer = value.strip().lower()
    if answer in {"yes", "y"}:
        return "yes"
    if answer in {"no", "n"}:
        return "no"
    raise ValueError("Please answer yes or no.")


@dataclass(frozen=True)
class Step:
    key: str
    question: str
    validate: Callable[[str], str]


STEPS: tuple[Step, ...] = (
    Step("company_name", "What is the name of your company?", _required(200)),
    Step("contact_name", "What is your name?", _required(200)),
    Step("email", "Which email address should we use to reply?", normalize_email),
    Step(
        "website",
        "What is your company website? (type 'skip' if you prefer not to say)",
        _optional(normalize_website),
    ),
    Step("industry", "Which industry are you in? (or 'skip')", _optional(_required(120))),
    Step(
        "region", "Which country or region are you based in? (or 'skip')", _optional(_required(120))
    ),
    Step(
        "problem_statement",
        "Briefly describe the challenge you would like help with.",
        _required(2000, minimum=10, multiline=True),
    ),
    Step(
        "consent",
        "May AInsurtech store these details and contact you about this enquiry? (yes/no)",
        _consent,
    ),
)


@dataclass
class ChatReply:
    session_id: uuid.UUID
    status: ConversationStatus
    question: str | None
    error: str | None = None
    session_token: str | None = None


async def start(session: AsyncSession, settings: Settings) -> ChatReply:
    slug = settings.public_intake_workspace_slug
    workspace = await identity_repo.get_workspace_by_slug(session, slug) if slug else None
    if workspace is None:
        raise NotFoundError("Lead intake is not available")
    token = new_opaque_token()
    conversation = LeadConversation(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        token_hash=hash_token(token),
        expires_at=datetime.now(UTC) + SESSION_TTL,
        answers={},
    )
    session.add(conversation)
    await session.commit()
    return ChatReply(conversation.id, conversation.status, STEPS[0].question, session_token=token)


async def answer(
    session: AsyncSession, session_id: uuid.UUID, token: str, message: str
) -> ChatReply:
    conversation = await session.get(LeadConversation, session_id, with_for_update=True)
    if conversation is None or not tokens_match(conversation.token_hash, hash_token(token)):
        raise NotFoundError("Chat session not found")
    if conversation.status != ConversationStatus.OPEN:
        raise AppError("This conversation has ended", code="conversation_closed")
    if conversation.expires_at <= datetime.now(UTC):
        conversation.status = ConversationStatus.EXPIRED
        conversation.answers = {}
        await session.commit()
        raise AppError("This conversation has expired", code="conversation_expired")

    step = STEPS[conversation.step]
    try:
        value = step.validate(message)
    except ValueError as exc:
        return ChatReply(conversation.id, conversation.status, step.question, error=str(exc))

    conversation.answers = {**conversation.answers, step.key: value}
    conversation.step += 1
    if conversation.step < len(STEPS):
        await session.commit()
        return ChatReply(conversation.id, conversation.status, STEPS[conversation.step].question)

    if value == "no":
        conversation.status = ConversationStatus.DECLINED
        conversation.answers = {}  # nothing is kept without consent
        await session.commit()
        return ChatReply(
            conversation.id, conversation.status, "Understood. We have not stored your details."
        )

    answers = conversation.answers
    data = ProspectCreate(
        company_name=answers["company_name"],
        website=answers["website"] or None,
        industry=answers["industry"] or None,
        region=answers["region"] or None,
        problem_statement=answers["problem_statement"],
        consent_status=ConsentStatus.GRANTED,
        consent_source="Website chat intake",
        contacts=[ContactIn(name=answers["contact_name"], email=answers["email"], is_primary=True)],
    )
    conversation.status = ConversationStatus.COMPLETED
    prospect = await prospect_service.create_prospect(
        session,
        workspace_id=conversation.workspace_id,
        data=data,
        lead_source=LeadSource.CHATBOT,
        principal=None,
        actor_type="public_intake",
    )
    conversation.prospect_id = prospect.id
    await session.commit()
    return ChatReply(
        conversation.id,
        conversation.status,
        "Thank you. Our team will review your enquiry and get in touch.",
    )
