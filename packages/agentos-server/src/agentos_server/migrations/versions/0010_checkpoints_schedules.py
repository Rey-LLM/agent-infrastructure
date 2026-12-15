"""Add durable run checkpoints and recurring workflow schedules tables."""

from alembic import op
from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
)

revision = "0010_checkpoints_schedules"
down_revision = "0009_evals_traces"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "run_checkpoints",
        Column("workspace_id", String(64), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("run_id", String(32), nullable=False),
        Column("node_id", String(64), nullable=False),
        Column("fence", Integer, nullable=False),
        Column("status", String(16), nullable=False),
        Column("step_states", JSON, nullable=False),
        Column("step_outputs", JSON, nullable=False),
        Column("created_at", BigInteger, nullable=False),
        ForeignKeyConstraint(["workspace_id", "run_id"], ["runs.workspace_id", "runs.id"]),
    )
    op.create_index(
        "ix_checkpoints_run", "run_checkpoints", ["workspace_id", "run_id", "created_at"]
    )

    op.create_table(
        "workflow_schedules",
        Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("name", String(64), nullable=False),
        Column("workflow_id", String(64), nullable=False),
        Column("revision", String(64), nullable=False),
        Column("actor_id", String(64), nullable=False),
        Column("interval_seconds", Integer, nullable=False),
        Column("status", String(16), nullable=False),
        Column("run_count", Integer, nullable=False),
        Column("max_runs", Integer),
        Column("next_run_at", BigInteger, nullable=False),
        Column("last_run_id", String(32)),
        Column("created_at", BigInteger, nullable=False),
        UniqueConstraint("workspace_id", "name", name="uq_schedule_name"),
    )
    op.create_index("ix_schedules_due", "workflow_schedules", ["status", "next_run_at"])


def downgrade() -> None:
    op.drop_index("ix_schedules_due", table_name="workflow_schedules")
    op.drop_table("workflow_schedules")
    op.drop_index("ix_checkpoints_run", table_name="run_checkpoints")
    op.drop_table("run_checkpoints")
