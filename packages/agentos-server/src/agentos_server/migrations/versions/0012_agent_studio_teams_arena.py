"""Add Agent Studio, Playground, Multi-Agent Teams, and Model Arena tables."""

from alembic import op
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

revision = "0012_agent_studio_teams_arena"
down_revision = "0011_schedule_cron_and_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_revisions",
        Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
        Column("agent_id", String(64), primary_key=True),
        Column("revision", String(64), primary_key=True),
        Column("version", Integer, nullable=False),
        Column("name", String(128), nullable=False),
        Column("role", String(128), nullable=False),
        Column("canonical_spec", Text, nullable=False),
        Column("created_by", String(64), nullable=False),
        Column("created_at", BigInteger, nullable=False),
    )
    op.create_index(
        "ix_agent_revisions_lookup", "agent_revisions", ["workspace_id", "agent_id", "version"]
    )

    op.create_table(
        "playground_sessions",
        Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("actor_id", String(64), nullable=False),
        Column("agent_id", String(64), nullable=False),
        Column("agent_revision", String(64), nullable=False),
        Column("title", String(128), nullable=False),
        Column("state_session_id", String(64), nullable=False),
        Column("created_at", BigInteger, nullable=False),
        Column("updated_at", BigInteger, nullable=False),
        ForeignKeyConstraint(
            ["workspace_id", "agent_id", "agent_revision"],
            [
                "agent_revisions.workspace_id",
                "agent_revisions.agent_id",
                "agent_revisions.revision",
            ],
        ),
    )
    op.create_index(
        "ix_playground_sessions_actor",
        "playground_sessions",
        ["workspace_id", "actor_id", "updated_at"],
    )

    op.create_table(
        "playground_turns",
        Column("workspace_id", String(64), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("session_id", String(32), nullable=False),
        Column("turn_index", Integer, nullable=False),
        Column("actor_id", String(64), nullable=False),
        Column("agent_id", String(64), nullable=False),
        Column("agent_revision", String(64), nullable=False),
        Column("status", String(24), nullable=False),
        Column("execution_mode", String(24), nullable=False),
        Column("user_message", Text, nullable=False),
        Column("assistant_message", Text),
        Column("structured_output", JSON),
        Column("tool_calls", JSON, nullable=False),
        Column("timeline", JSON, nullable=False),
        Column("diagnosis", JSON),
        Column("provider", String(64)),
        Column("model", String(128)),
        Column("routing_mode", String(32)),
        Column("model_request_id", String(32)),
        Column("input_tokens", Integer),
        Column("output_tokens", Integer),
        Column("charged_nanos", BigInteger),
        Column("cost_usd", String(32)),
        Column("elapsed_ms", BigInteger),
        Column("error_code", String(64)),
        Column("parent_turn_id", String(32)),
        Column("pending_options", JSON),
        Column("created_at", BigInteger, nullable=False),
        Column("finished_at", BigInteger),
        ForeignKeyConstraint(
            ["workspace_id", "session_id"],
            ["playground_sessions.workspace_id", "playground_sessions.id"],
        ),
    )
    op.create_index(
        "ix_playground_turns_session",
        "playground_turns",
        ["workspace_id", "session_id", "turn_index"],
    )

    op.create_table(
        "team_revisions",
        Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
        Column("team_id", String(64), primary_key=True),
        Column("revision", String(64), primary_key=True),
        Column("version", Integer, nullable=False),
        Column("name", String(128), nullable=False),
        Column("pattern", String(32), nullable=False),
        Column("canonical_spec", Text, nullable=False),
        Column("created_by", String(64), nullable=False),
        Column("created_at", BigInteger, nullable=False),
    )
    op.create_index(
        "ix_team_revisions_lookup", "team_revisions", ["workspace_id", "team_id", "version"]
    )

    op.create_table(
        "team_runs",
        Column("workspace_id", String(64), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("team_id", String(64), nullable=False),
        Column("team_revision", String(64), nullable=False),
        Column("actor_id", String(64), nullable=False),
        Column("idempotency_key", String(64), nullable=False),
        Column("status", String(24), nullable=False),
        Column("execution_mode", String(24), nullable=False),
        Column("task", Text, nullable=False),
        Column("budget_calls_limit", Integer, nullable=False),
        Column("budget_tokens_limit", Integer, nullable=False),
        Column("budget_cost_nanos_limit", BigInteger),
        Column("calls_used", Integer, nullable=False),
        Column("tokens_used", Integer, nullable=False),
        Column("cost_nanos_used", BigInteger),
        Column("max_delegation_depth", Integer, nullable=False),
        Column("max_handoffs", Integer, nullable=False),
        Column("shared_context", JSON, nullable=False),
        Column("handoffs", JSON, nullable=False),
        Column("final_output", Text),
        Column("error_code", String(64)),
        Column("created_at", BigInteger, nullable=False),
        Column("finished_at", BigInteger),
        ForeignKeyConstraint(
            ["workspace_id", "team_id", "team_revision"],
            [
                "team_revisions.workspace_id",
                "team_revisions.team_id",
                "team_revisions.revision",
            ],
        ),
        UniqueConstraint("workspace_id", "actor_id", "idempotency_key", name="uq_team_runs_idemp"),
    )
    op.create_index("ix_team_runs_workspace", "team_runs", ["workspace_id", "created_at"])

    op.create_table(
        "arena_runs",
        Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("actor_id", String(64), nullable=False),
        Column("name", String(128), nullable=False),
        Column("task_prompt", Text, nullable=False),
        Column("paid_authorized", Boolean, nullable=False),
        Column("results", JSON, nullable=False),
        Column("created_at", BigInteger, nullable=False),
    )
    op.create_index("ix_arena_runs_workspace", "arena_runs", ["workspace_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_arena_runs_workspace", table_name="arena_runs")
    op.drop_table("arena_runs")
    op.drop_index("ix_team_runs_workspace", table_name="team_runs")
    op.drop_table("team_runs")
    op.drop_index("ix_team_revisions_lookup", table_name="team_revisions")
    op.drop_table("team_revisions")
    op.drop_index("ix_playground_turns_session", table_name="playground_turns")
    op.drop_table("playground_turns")
    op.drop_index("ix_playground_sessions_actor", table_name="playground_sessions")
    op.drop_table("playground_sessions")
    op.drop_index("ix_agent_revisions_lookup", table_name="agent_revisions")
    op.drop_table("agent_revisions")
