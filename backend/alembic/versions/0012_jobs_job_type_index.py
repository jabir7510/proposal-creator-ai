"""add composite index for filtering jobs by job_type

Revision ID: 0012
Revises: 0011
"""

from alembic import op

revision = "0012"
down_revision: str | None = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        op.f("ix_jobs_workspace_id_prospect_id_job_type_created_at"),
        "jobs",
        ["workspace_id", "prospect_id", "job_type", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_jobs_workspace_id_prospect_id_job_type_created_at"),
        table_name="jobs",
    )
