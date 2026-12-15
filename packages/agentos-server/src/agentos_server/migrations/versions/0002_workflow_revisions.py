"""Persist immutable, workspace-scoped workflow revisions."""

import sqlalchemy as sa
from alembic import op

revision = "0002_workflow_revisions"
down_revision = "0001_workspace"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workflow_revisions",
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id"),
            primary_key=True,
        ),
        sa.Column("workflow_id", sa.String(64), primary_key=True),
        sa.Column("revision", sa.String(64), primary_key=True),
        sa.Column("canonical_spec", sa.Text(), nullable=False),
    )
    op.create_table(
        "audit_records",
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id"),
            primary_key=True,
        ),
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("resource_id", sa.String(64), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("timestamp", sa.String(32), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("audit_records")
    op.drop_table("workflow_revisions")
