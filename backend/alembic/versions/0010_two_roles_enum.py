"""two enum roles (super_admin, staff), drop workspace_roles table

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0010"
down_revision: str | None = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        op.f("fk_workspace_memberships_workspace_id_workspace_roles"),
        "workspace_memberships",
        type_="foreignkey",
    )
    op.drop_index(
        op.f("ix_workspace_memberships_custom_role_id"), table_name="workspace_memberships"
    )
    op.add_column(
        "workspace_memberships",
        sa.Column(
            "role",
            sa.Enum(
                "super_admin",
                "staff",
                name="role",
                native_enum=False,
                length=40,
                create_constraint=True,
            ),
            server_default="staff",
            nullable=False,
        ),
    )
    op.execute(
        "UPDATE workspace_memberships "
        "SET role = CASE WHEN is_super_admin THEN 'super_admin' ELSE 'staff' END"
    )
    op.drop_column("workspace_memberships", "custom_role_id")
    op.drop_column("workspace_memberships", "is_super_admin")
    op.drop_index(op.f("ix_workspace_roles_workspace_id"), table_name="workspace_roles")
    op.drop_table("workspace_roles")


def downgrade() -> None:
    op.create_table(
        "workspace_roles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("permissions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_workspace_roles_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspace_roles")),
        sa.UniqueConstraint("workspace_id", "id", name=op.f("uq_workspace_roles_workspace_id_id")),
        sa.UniqueConstraint(
            "workspace_id", "name", name=op.f("uq_workspace_roles_workspace_id_name")
        ),
    )
    op.create_index(op.f("ix_workspace_roles_workspace_id"), "workspace_roles", ["workspace_id"])
    op.add_column(
        "workspace_memberships",
        sa.Column("is_super_admin", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "workspace_memberships",
        sa.Column("custom_role_id", sa.Uuid(), nullable=True),
    )
    op.execute("UPDATE workspace_memberships SET is_super_admin = (role = 'super_admin')")
    op.drop_column("workspace_memberships", "role")
    op.create_index(
        op.f("ix_workspace_memberships_custom_role_id"),
        "workspace_memberships",
        ["custom_role_id"],
    )
    op.create_foreign_key(
        op.f("fk_workspace_memberships_workspace_id_workspace_roles"),
        "workspace_memberships",
        "workspace_roles",
        ["workspace_id", "custom_role_id"],
        ["workspace_id", "id"],
        ondelete="RESTRICT",
    )
