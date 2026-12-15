"""Reserve model usage under the workspace lock and retain sanitized accounting."""

from alembic import op
from sqlalchemy import BigInteger, Column, ForeignKey, Integer, String

revision = "0005_model_attempts"
down_revision = "0004_node_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_attempts",
        Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("request_id", String(32), nullable=False),
        Column("route", String(64), nullable=False),
        Column("provider", String(64), nullable=False),
        Column("model", String(128), nullable=False),
        Column("classification", String(8), nullable=False),
        Column("price_version", String(64)),
        Column("state", String(32), nullable=False),
        Column("reason", String(64)),
        Column("created_at", BigInteger, nullable=False),
        Column("elapsed_ms", BigInteger),
        Column("estimated_input", Integer, nullable=False),
        Column("reserved_output", Integer, nullable=False),
        Column("input_tokens", Integer),
        Column("output_tokens", Integer),
        Column("charged_tokens", BigInteger, nullable=False),
        Column("charged_nanos", BigInteger),
    )
    op.create_index("ix_model_request", "model_attempts", ["workspace_id", "request_id"])


def downgrade() -> None:
    op.drop_table("model_attempts")
