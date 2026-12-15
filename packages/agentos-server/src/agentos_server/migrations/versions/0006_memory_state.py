"""Private memory with a coalesced projection queue and revisioned session state."""

from alembic import op
from sqlalchemy import JSON, BigInteger, Boolean, Column, ForeignKey, Integer, String, Text

revision = "0006_memory_state"
down_revision = "0005_model_attempts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "memories",
        Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
        Column("id", String(32), primary_key=True),
        Column("owner", String(64), nullable=False),
        Column("content", Text),
        Column("source", String(64), nullable=False),
        Column("revision", Integer, nullable=False),
        Column("updated_at", BigInteger, nullable=False),
        Column("expires_at", BigInteger),
        Column("indexable", Boolean, nullable=False),
        Column("projected", Integer, nullable=False),
    )
    op.create_index("ix_memory_owner", "memories", ["workspace_id", "owner", "updated_at"])
    op.create_table(
        "state_revisions",
        Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
        Column("owner", String(64), primary_key=True),
        Column("session_id", String(64), primary_key=True),
        Column("revision", Integer, primary_key=True),
        Column("event_id", String(32), nullable=False),
        Column("patch", JSON, nullable=False),
        Column("fields", JSON, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("state_revisions")
    op.drop_table("memories")
