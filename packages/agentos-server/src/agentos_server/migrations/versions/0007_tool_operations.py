"""Fence native fixture tool operations and deduplicate local review markers."""

from alembic import op
from sqlalchemy import BigInteger, Column, ForeignKeyConstraint, Integer, String

revision = "0007_tool_operations"
down_revision = "0006_memory_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tool_operations",
        Column("workspace_id", String(64), primary_key=True),
        Column("run_id", String(32), primary_key=True),
        Column("node_id", String(64), primary_key=True),
        Column("fence", Integer, primary_key=True),
        Column("operation_id", String(64), nullable=False),
        Column("tool", String(64), nullable=False),
        Column("manifest_digest", String(64), nullable=False),
        Column("state", String(16), nullable=False),
        Column("held_at", BigInteger, nullable=False),
        Column("dispatched_at", BigInteger),
        Column("finished_at", BigInteger),
        Column("output_digest", String(64)),
        Column("reason", String(64)),
        ForeignKeyConstraint(
            ["workspace_id", "run_id", "node_id", "fence"],
            [
                "node_attempts.workspace_id",
                "node_attempts.run_id",
                "node_attempts.node_id",
                "node_attempts.fence",
            ],
        ),
    )
    op.create_table(
        "fixture_markers",
        Column("workspace_id", String(64), primary_key=True),
        Column("operation_id", String(64), primary_key=True),
        Column("run_id", String(32), nullable=False),
        Column("node_id", String(64), nullable=False),
        Column("recorded_at", BigInteger, nullable=False),
        ForeignKeyConstraint(
            ["workspace_id", "run_id", "node_id"],
            ["node_jobs.workspace_id", "node_jobs.run_id", "node_jobs.node_id"],
        ),
    )


def downgrade() -> None:
    op.drop_table("fixture_markers")
    op.drop_table("tool_operations")
