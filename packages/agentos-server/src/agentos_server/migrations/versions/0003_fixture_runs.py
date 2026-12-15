"""Add a durable fixture run queue and per-run events."""

import sqlalchemy as sa
from alembic import op

revision = "0003_fixture_runs"
down_revision = "0002_workflow_revisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "runs",
        sa.Column("workspace_id", sa.String(64), primary_key=True),
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("workflow_id", sa.String(64), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.String(32), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.ForeignKeyConstraint(
            ["workspace_id", "workflow_id", "revision"],
            [
                "workflow_revisions.workspace_id",
                "workflow_revisions.workflow_id",
                "workflow_revisions.revision",
            ],
        ),
        sa.UniqueConstraint(
            "workspace_id", "actor_id", "idempotency_key", name="uq_runs_idempotency"
        ),
    )
    op.create_index("ix_runs_queue", "runs", ["status", "created_at", "id"])
    op.create_table(
        "run_events",
        sa.Column("workspace_id", sa.String(64), primary_key=True),
        sa.Column("run_id", sa.String(32), primary_key=True),
        sa.Column("run_seq", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.String(32), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("timestamp", sa.String(32), nullable=False),
        sa.Column("correlation_id", sa.String(32), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id", "run_id"], ["runs.workspace_id", "runs.id"]),
    )


def downgrade() -> None:
    op.drop_table("run_events")
    op.drop_index("ix_runs_queue", table_name="runs")
    op.drop_table("runs")
