"""Email delivery state table (CLAUDE.md section 12) and message construction."""

import itertools
import uuid

import pytest

from app.core.config import Settings
from app.core.errors import ConflictError
from app.models.proposals import EmailDelivery, EmailDeliveryStatus
from app.providers.email import (
    EmailRejectedError,
    OutgoingEmail,
    build_message,
    mask_email,
    message_id_for,
)
from app.services import email_state

S = EmailDeliveryStatus
EXPECTED = {
    (S.DRAFT, S.APPROVAL_PENDING),
    (S.APPROVAL_PENDING, S.APPROVED),
    (S.APPROVED, S.QUEUED),
    (S.QUEUED, S.SENDING),
    (S.SENDING, S.SENT),
    (S.SENDING, S.FAILED),
    (S.SENDING, S.NEEDS_REVIEW),
    (S.NEEDS_REVIEW, S.SENT),  # manual resolution of an uncertain outcome
    (S.NEEDS_REVIEW, S.FAILED),
    *((s, S.CANCELLED) for s in (S.DRAFT, S.APPROVAL_PENDING, S.APPROVED, S.QUEUED)),
}


@pytest.mark.parametrize(("source", "target"), list(itertools.product(S, S)))
def test_transition_table(source: S, target: S) -> None:
    delivery = EmailDelivery(status=source)
    if (source, target) in EXPECTED:
        email_state.transition(delivery, target)
        assert delivery.status == target
    else:
        with pytest.raises(ConflictError) as exc:
            email_state.transition(delivery, target)
        assert exc.value.code == "invalid_email_transition"
        assert delivery.status == source


def test_terminal_states_are_final() -> None:
    assert {S.SENT, S.FAILED, S.CANCELLED} == email_state.TERMINAL


def test_transition_timestamps() -> None:
    delivery = EmailDelivery(status=S.QUEUED)
    email_state.transition(delivery, S.SENDING)
    assert delivery.attempted_at is not None and delivery.sent_at is None
    email_state.transition(delivery, S.SENT)
    assert delivery.sent_at is not None


def _email(**overrides: str) -> OutgoingEmail:
    values = {
        "message_id": "<proposal-delivery-1@example.test>",
        "recipient": "claims@example.com",
        "subject": "Proposal",
        "body": "Hello\nWorld",
    }
    values.update(overrides)
    return OutgoingEmail(attachment_name="p.pdf", attachment=b"%PDF-1.7", **values)


def test_message_has_attachment_and_deterministic_id() -> None:
    settings = Settings()
    delivery_id = uuid.uuid4()
    assert message_id_for(settings, delivery_id) == message_id_for(settings, delivery_id)
    message = build_message(settings, _email(message_id=message_id_for(settings, delivery_id)))
    assert message["Message-ID"] == f"<proposal-delivery-{delivery_id}@example.test>"
    [attachment] = list(message.iter_attachments())
    assert attachment.get_content_type() == "application/pdf"
    assert attachment.get_content() == b"%PDF-1.7"


@pytest.mark.parametrize(
    "overrides",
    [
        {"subject": "Hi\r\nBcc: x@example.com"},
        {"recipient": "a@example.com\nBcc: x@example.com"},
        {"subject": "Hi\u2028Bcc: x@example.com"},
    ],
)
def test_message_refuses_header_injection(overrides: dict[str, str]) -> None:
    with pytest.raises(EmailRejectedError) as exc:
        build_message(Settings(), _email(**overrides))
    assert exc.value.code == "header_injection"


@pytest.mark.parametrize(
    ("address", "masked"),
    [("claims@example.com", "c***@example.com"), ("x", "***"), ("@d.com", "***@d.com")],
)
def test_mask_email(address: str, masked: str) -> None:
    assert mask_email(address) == masked
