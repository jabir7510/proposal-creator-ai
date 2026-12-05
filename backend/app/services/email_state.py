"""The single transition function for email deliveries (CLAUDE.md section 12).

draft -> approval_pending -> approved -> queued -> sending -> sent | failed | needs_review;
cancelled from any state before sending. needs_review -> sent | failed only when a person records
the confirmed outcome (never by resending; ADR 0011). Everything else is 409; terminal states
are final.
"""

from datetime import UTC, datetime

from app.core.errors import ConflictError
from app.models.proposals import EmailDelivery, EmailDeliveryStatus

S = EmailDeliveryStatus
ALLOWED: dict[EmailDeliveryStatus, frozenset[EmailDeliveryStatus]] = {
    S.DRAFT: frozenset({S.APPROVAL_PENDING, S.CANCELLED}),
    S.APPROVAL_PENDING: frozenset({S.APPROVED, S.CANCELLED}),
    S.APPROVED: frozenset({S.QUEUED, S.CANCELLED}),
    S.QUEUED: frozenset({S.SENDING, S.CANCELLED}),
    S.SENDING: frozenset({S.SENT, S.FAILED, S.NEEDS_REVIEW}),
    S.SENT: frozenset(),
    S.FAILED: frozenset(),
    S.NEEDS_REVIEW: frozenset({S.SENT, S.FAILED}),  # manual resolution only
    S.CANCELLED: frozenset(),
}
TERMINAL = frozenset(s for s, targets in ALLOWED.items() if not targets)

__all__ = ["ALLOWED", "TERMINAL", "EmailDeliveryStatus", "transition"]


def transition(delivery: EmailDelivery, new_status: EmailDeliveryStatus) -> None:
    if new_status not in ALLOWED[delivery.status]:
        raise ConflictError(
            f"Email cannot move from {delivery.status.value} to {new_status.value}",
            code="invalid_email_transition",
        )
    now = datetime.now(UTC)
    if new_status == S.SENDING:
        delivery.attempted_at = now
    elif new_status == S.SENT:
        delivery.sent_at = now
    delivery.status = new_status
