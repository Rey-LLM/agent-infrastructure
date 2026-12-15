"""Add durable approvals and workspace artifacts tables."""

from alembic import op
from sqlalchemy import (
    BigInteger,
    Column,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

revision = "0008_approvals_artifacts"
down_revision = "0007_tool_operations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "approvals",
        Column("workspace_id", String(64), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("run_id", String(32), nullable=False),
        Column("node_id", String(64), nullable=False),
        Column("action", String(64), nullable=False),
        Column("requested_by", String(64), nullable=False),
        Column("status", String(16), nullable=False),
        Column("created_at", BigInteger, nullable=False),
        Column("expires_at", BigInteger, nullable=False),
        Column("decided_by", String(64)),
        Column("decided_at", BigInteger),
        Column("reason", String(256)),
        ForeignKeyConstraint(["workspace_id", "run_id"], ["runs.workspace_id", "runs.id"]),
        UniqueConstraint("workspace_id", "run_id", "node_id", name="uq_approvals_run_node"),
    )
    op.create_index("ix_approvals_status", "approvals", ["workspace_id", "status", "expires_at"])

    op.create_table(
        "workspace_artifacts",
        Column("workspace_id", String(64), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("run_id", String(32), nullable=False),
        Column("node_id", String(64), nullable=False),
        Column("operation_id", String(64), nullable=False),
        Column("name", String(128), nullable=False),
        Column("content_type", String(64), nullable=False),
        Column("sha256", String(64), nullable=False),
        Column("size_bytes", Integer, nullable=False),
        Column("content", Text, nullable=False),
        Column("created_at", BigInteger, nullable=False),
        ForeignKeyConstraint(["workspace_id", "run_id"], ["runs.workspace_id", "runs.id"]),
        UniqueConstraint("workspace_id", "operation_id", name="uq_artifacts_operation"),
    )


def downgrade() -> None:
    op.drop_table("workspace_artifacts")
    op.drop_index("ix_approvals_status", table_name="approvals")
    op.drop_table("approvals")
