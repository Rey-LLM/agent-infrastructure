"""Add cron_expr to workflow_schedules and composite workspace lookup indexes."""

from alembic import op
from sqlalchemy import Column, String

revision = "0011_schedule_cron_and_indexes"
down_revision = "0010_checkpoints_schedules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workflow_schedules", Column("cron_expr", String(64)))
    op.create_index("ix_runs_workspace_created", "runs", ["workspace_id", "created_at"])
    op.create_index("ix_approvals_run", "approvals", ["workspace_id", "run_id"])
    op.create_index("ix_tool_ops_run", "tool_operations", ["workspace_id", "run_id"])


def downgrade() -> None:
    op.drop_index("ix_tool_ops_run", table_name="tool_operations")
    op.drop_index("ix_approvals_run", table_name="approvals")
    op.drop_index("ix_runs_workspace_created", table_name="runs")
    op.drop_column("workflow_schedules", "cron_expr")
