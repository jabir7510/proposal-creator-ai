"""Approval/email (phase 8) indexes on the shared proposal tables (migration 0007).

Declared here, not in proposals.py, so the approval track owns them. Partial unique indexes make
the database the last line of defence against a duplicate send.
"""

from sqlalchemy import Index, text

from app.models.proposals import ApprovalEvent, EmailDelivery

# Approval history per proposal (GET /proposals/{id}/approval).
Index(
    "ix_approval_events_workspace_id_proposal_id_created_at",
    ApprovalEvent.workspace_id,
    ApprovalEvent.proposal_id,
    ApprovalEvent.created_at,
)
# At most one editable or in-approval email per proposal.
Index(
    "uq_email_deliveries_open_per_proposal",
    EmailDelivery.proposal_id,
    unique=True,
    postgresql_where=text("status IN ('draft', 'approval_pending', 'approved')"),
)
# One approval is sent at most once. A definite failure frees it for a new delivery; an unknown
# outcome (needs_review) keeps it blocked until a human has checked.
Index(
    "uq_email_deliveries_send_per_approval",
    EmailDelivery.approval_event_id,
    unique=True,
    postgresql_where=text("status IN ('queued', 'sending', 'sent', 'needs_review')"),
)
