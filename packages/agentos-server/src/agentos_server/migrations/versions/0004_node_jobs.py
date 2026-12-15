"""Track per-node state and fenced attempts. Existing queued runs expand on first claim."""

from alembic import op
from sqlalchemy import JSON, BigInteger, Column, ForeignKeyConstraint, Integer, String

revision = "0004_node_jobs"
down_revision = "0003_fixture_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("run_events", Column("node_id", String(64)))
    op.add_column("run_events", Column("fence", Integer))
    op.create_table(
        "node_jobs",
        Column("workspace_id", String(64), primary_key=True),
        Column("run_id", String(32), primary_key=True),
        Column("node_id", String(64), primary_key=True),
        Column("position", Integer, nullable=False),
        Column("status", String(16), nullable=False),
        Column("owner", String(64)),
        Column("fence", Integer, nullable=False),
        Column("available_at", BigInteger, nullable=False),
        Column("deadline", BigInteger, nullable=False),
        Column("result", JSON),
        Column("error_code", String(64)),
        ForeignKeyConstraint(["workspace_id", "run_id"], ["runs.workspace_id", "runs.id"]),
    )
    op.create_index("ix_node_due", "node_jobs", ["status", "available_at"])
    op.create_table(
        "node_attempts",
        Column("workspace_id", String(64), primary_key=True),
        Column("run_id", String(32), primary_key=True),
        Column("node_id", String(64), primary_key=True),
        Column("fence", Integer, primary_key=True),
        Column("owner", String(64), nullable=False),
        Column("status", String(16), nullable=False),
        Column("model_calls", Integer, nullable=False, server_default="0"),
        Column("tool_calls", Integer, nullable=False, server_default="0"),
        Column("started_at", BigInteger, nullable=False),
        Column("finished_at", BigInteger),
        Column("error_code", String(64)),
        ForeignKeyConstraint(
            ["workspace_id", "run_id", "node_id"],
            ["node_jobs.workspace_id", "node_jobs.run_id", "node_jobs.node_id"],
        ),
    )


def downgrade() -> None:
    op.drop_column("run_events", "fence")
    op.drop_column("run_events", "node_id")
    op.drop_table("node_attempts")
    op.drop_table("node_jobs")
