"""Add evaluation runs and structured trace spans tables."""

from alembic import op
from sqlalchemy import JSON, BigInteger, Column, ForeignKey, Integer, String

revision = "0009_evals_traces"
down_revision = "0008_approvals_artifacts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eval_runs",
        Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("suite_name", String(64), nullable=False),
        Column("workflow_id", String(64), nullable=False),
        Column("revision", String(64), nullable=False),
        Column("status", String(16), nullable=False),
        Column("total_cases", Integer, nullable=False),
        Column("passed_cases", Integer, nullable=False),
        Column("score_bps", Integer, nullable=False),
        Column("results", JSON, nullable=False),
        Column("created_at", BigInteger, nullable=False),
    )
    op.create_index("ix_eval_runs_workspace", "eval_runs", ["workspace_id", "created_at"])

    op.create_table(
        "trace_spans",
        Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
        Column("span_id", String(32), primary_key=True),
        Column("trace_id", String(32), nullable=False),
        Column("parent_span_id", String(32)),
        Column("run_id", String(32)),
        Column("node_id", String(64)),
        Column("name", String(128), nullable=False),
        Column("kind", String(16), nullable=False),
        Column("status", String(16), nullable=False),
        Column("started_at", BigInteger, nullable=False),
        Column("ended_at", BigInteger, nullable=False),
        Column("duration_ms", BigInteger, nullable=False),
        Column("attributes", JSON, nullable=False),
    )
    op.create_index(
        "ix_trace_spans_trace", "trace_spans", ["workspace_id", "trace_id", "started_at"]
    )
    op.create_index("ix_trace_spans_run", "trace_spans", ["workspace_id", "run_id", "started_at"])


def downgrade() -> None:
    op.drop_index("ix_trace_spans_run", table_name="trace_spans")
    op.drop_index("ix_trace_spans_trace", table_name="trace_spans")
    op.drop_table("trace_spans")
    op.drop_index("ix_eval_runs_workspace", table_name="eval_runs")
    op.drop_table("eval_runs")
