"""approval history index and duplicate-send guards for email deliveries

Revision ID: 0007
Revises: 0002
"""

import sqlalchemy as sa

from alembic import op

revision = "0007"
down_revision: str | None = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_approval_events_workspace_id_proposal_id_created_at",
        "approval_events",
        ["workspace_id", "proposal_id", "created_at"],
    )
    op.create_index(
        "uq_email_deliveries_open_per_proposal",
        "email_deliveries",
        ["proposal_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('draft', 'approval_pending', 'approved')"),
    )
    op.create_index(
        "uq_email_deliveries_send_per_approval",
        "email_deliveries",
        ["approval_event_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'sending', 'sent', 'needs_review')"),
    )


def downgrade() -> None:
    op.drop_index("uq_email_deliveries_send_per_approval", table_name="email_deliveries")
    op.drop_index("uq_email_deliveries_open_per_proposal", table_name="email_deliveries")
    op.drop_index(
        "ix_approval_events_workspace_id_proposal_id_created_at", table_name="approval_events"
    )
