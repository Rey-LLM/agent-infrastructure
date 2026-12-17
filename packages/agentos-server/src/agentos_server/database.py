"""Async storage construction, migrations, and workspace-scoped queries."""

import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Any, cast

from agentos.contracts import WorkspaceView
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    event,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import URL, Connection
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from agentos_server.profile import LOCAL_WORKSPACE, LocalProfileError

metadata = MetaData()
workspaces = Table(
    "workspaces",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("name", String(128), nullable=False),
)
workflow_revisions = Table(
    "workflow_revisions",
    metadata,
    Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
    Column("workflow_id", String(64), primary_key=True),
    Column("revision", String(64), primary_key=True),
    Column("canonical_spec", Text, nullable=False),
)
audit_records = Table(
    "audit_records",
    metadata,
    Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
    Column("id", String(32), primary_key=True),
    Column("actor_id", String(64), nullable=False),
    Column("action", String(64), nullable=False),
    Column("resource_id", String(64), nullable=False),
    Column("revision", String(64), nullable=False),
    Column("timestamp", String(32), nullable=False),
)
runs = Table(
    "runs",
    metadata,
    Column("workspace_id", String(64), primary_key=True),
    Column("id", String(32), primary_key=True),
    Column("workflow_id", String(64), nullable=False),
    Column("revision", String(64), nullable=False),
    Column("actor_id", String(64), nullable=False),
    Column("idempotency_key", String(64), nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_at", String(32), nullable=False),
    Column("result", JSON),
    Column("error_code", String(64)),
    ForeignKeyConstraint(
        ["workspace_id", "workflow_id", "revision"],
        [
            "workflow_revisions.workspace_id",
            "workflow_revisions.workflow_id",
            "workflow_revisions.revision",
        ],
    ),
    UniqueConstraint("workspace_id", "actor_id", "idempotency_key", name="uq_runs_idempotency"),
    Index("ix_runs_queue", "status", "created_at", "id"),
)
run_events = Table(
    "run_events",
    metadata,
    Column("workspace_id", String(64), primary_key=True),
    Column("run_id", String(32), primary_key=True),
    Column("run_seq", Integer, primary_key=True),
    Column("node_id", String(64)),
    Column("fence", Integer),
    Column("event_id", String(32), nullable=False),
    Column("type", String(32), nullable=False),
    Column("timestamp", String(32), nullable=False),
    Column("correlation_id", String(32), nullable=False),
    ForeignKeyConstraint(["workspace_id", "run_id"], ["runs.workspace_id", "runs.id"]),
)

jobs = Table(
    "node_jobs",
    metadata,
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
Index("ix_node_due", jobs.c.status, jobs.c.available_at)
attempts = Table(
    "node_attempts",
    metadata,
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

tool_operations = Table(
    "tool_operations",
    metadata,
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
fixture_markers = Table(
    "fixture_markers",
    metadata,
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

model_attempts = Table(
    "model_attempts",
    metadata,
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
Index("ix_model_request", model_attempts.c.workspace_id, model_attempts.c.request_id)

memories = Table(
    "memories",
    metadata,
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
Index("ix_memory_owner", memories.c.workspace_id, memories.c.owner, memories.c.updated_at)
state_revisions = Table(
    "state_revisions",
    metadata,
    Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
    Column("owner", String(64), primary_key=True),
    Column("session_id", String(64), primary_key=True),
    Column("revision", Integer, primary_key=True),
    Column("event_id", String(32), nullable=False),
    Column("patch", JSON, nullable=False),
    Column("fields", JSON, nullable=False),
)

approvals = Table(
    "approvals",
    metadata,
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
    Index("ix_approvals_status", "workspace_id", "status", "expires_at"),
)

workspace_artifacts = Table(
    "workspace_artifacts",
    metadata,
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

eval_runs = Table(
    "eval_runs",
    metadata,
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
    Index("ix_eval_runs_workspace", "workspace_id", "created_at"),
)

trace_spans = Table(
    "trace_spans",
    metadata,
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
    Index("ix_trace_spans_trace", "workspace_id", "trace_id", "started_at"),
    Index("ix_trace_spans_run", "workspace_id", "run_id", "started_at"),
)

run_checkpoints = Table(
    "run_checkpoints",
    metadata,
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
    Index("ix_checkpoints_run", "workspace_id", "run_id", "created_at"),
)

workflow_schedules = Table(
    "workflow_schedules",
    metadata,
    Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
    Column("id", String(32), primary_key=True),
    Column("name", String(64), nullable=False),
    Column("workflow_id", String(64), nullable=False),
    Column("revision", String(64), nullable=False),
    Column("actor_id", String(64), nullable=False),
    Column("interval_seconds", Integer, nullable=False),
    Column("cron_expr", String(64)),
    Column("status", String(16), nullable=False),
    Column("run_count", Integer, nullable=False),
    Column("max_runs", Integer),
    Column("next_run_at", BigInteger, nullable=False),
    Column("last_run_id", String(32)),
    Column("created_at", BigInteger, nullable=False),
    UniqueConstraint("workspace_id", "name", name="uq_schedule_name"),
    Index("ix_schedules_due", "status", "next_run_at"),
)
Index("ix_runs_workspace_created", runs.c.workspace_id, runs.c.created_at)
Index("ix_approvals_run", approvals.c.workspace_id, approvals.c.run_id)
Index("ix_tool_ops_run", tool_operations.c.workspace_id, tool_operations.c.run_id)

agent_revisions = Table(
    "agent_revisions",
    metadata,
    Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
    Column("agent_id", String(64), primary_key=True),
    Column("revision", String(64), primary_key=True),
    Column("version", Integer, nullable=False),
    Column("name", String(128), nullable=False),
    Column("role", String(128), nullable=False),
    Column("canonical_spec", Text, nullable=False),
    Column("created_by", String(64), nullable=False),
    Column("created_at", BigInteger, nullable=False),
    Index("ix_agent_revisions_lookup", "workspace_id", "agent_id", "version"),
)

playground_sessions = Table(
    "playground_sessions",
    metadata,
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
    Index("ix_playground_sessions_actor", "workspace_id", "actor_id", "updated_at"),
)

playground_turns = Table(
    "playground_turns",
    metadata,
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
    Index("ix_playground_turns_session", "workspace_id", "session_id", "turn_index"),
)

team_revisions = Table(
    "team_revisions",
    metadata,
    Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
    Column("team_id", String(64), primary_key=True),
    Column("revision", String(64), primary_key=True),
    Column("version", Integer, nullable=False),
    Column("name", String(128), nullable=False),
    Column("pattern", String(32), nullable=False),
    Column("canonical_spec", Text, nullable=False),
    Column("created_by", String(64), nullable=False),
    Column("created_at", BigInteger, nullable=False),
    Index("ix_team_revisions_lookup", "workspace_id", "team_id", "version"),
)

team_runs = Table(
    "team_runs",
    metadata,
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
    Index("ix_team_runs_workspace", "workspace_id", "created_at"),
)

arena_runs = Table(
    "arena_runs",
    metadata,
    Column("workspace_id", String(64), ForeignKey("workspaces.id"), primary_key=True),
    Column("id", String(32), primary_key=True),
    Column("actor_id", String(64), nullable=False),
    Column("name", String(128), nullable=False),
    Column("task_prompt", Text, nullable=False),
    Column("paid_authorized", Boolean, nullable=False),
    Column("results", JSON, nullable=False),
    Column("created_at", BigInteger, nullable=False),
    Index("ix_arena_runs_workspace", "workspace_id", "created_at"),
)

SQLITE_TIMEOUT_SECONDS = 3


def verify_sqlite_version(version: tuple[int, ...] = sqlite3.sqlite_version_info) -> None:
    backport = (3, 44, 6) <= version < (3, 45, 0) or (3, 50, 7) <= version < (3, 51, 0)
    if version < (3, 51, 3) and not backport:
        raise LocalProfileError(
            "SQLite needs the WAL reset fix. Use SQLite 3.51.3 or later, "
            "or install this project's uv-managed Python."
        )


def enable_sqlite_wal(path: Path) -> None:
    verify_sqlite_version()
    with closing(sqlite3.connect(path, timeout=SQLITE_TIMEOUT_SECONDS)) as connection:
        mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    if mode.lower() != "wal":
        raise LocalProfileError("SQLite could not enable WAL on the selected filesystem.")


def sqlite_engine(path: Path) -> AsyncEngine:
    verify_sqlite_version()
    engine = create_async_engine(
        URL.create("sqlite+aiosqlite", database=str(path)),
        connect_args={"timeout": SQLITE_TIMEOUT_SECONDS},
        hide_parameters=True,
        pool_size=1,
        max_overflow=0,
        pool_timeout=SQLITE_TIMEOUT_SECONDS,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def configure(dbapi_connection: Any, _: object) -> None:
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    @event.listens_for(engine.sync_engine, "begin")
    def begin(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def postgres_engine(url: str | URL) -> AsyncEngine:
    return create_async_engine(
        url,
        hide_parameters=True,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=10,
        pool_recycle=1800,
        connect_args={"timeout": 5, "command_timeout": 10},
    )


def _migration_config(connection: Connection | None = None) -> Config:
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).parent / "migrations").replace("%", "%%")
    )
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def schema_head() -> str:
    head = ScriptDirectory.from_config(_migration_config()).get_current_head()
    if head is None:
        raise RuntimeError("AgentOS migration resources are missing.")
    return head


def _run_upgrade(connection: Connection) -> None:
    command.upgrade(_migration_config(connection), "head")


async def migrate(
    engine: AsyncEngine,
    *,
    create_local_workspace: bool = False,
    hosted_workspace: str | None = None,
) -> None:
    async with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            # Concurrent migration processes must not race Alembic version changes.
            await connection.execute(text("SELECT pg_advisory_xact_lock(1527451889, 1)"))
        await connection.run_sync(_run_upgrade)
        if hosted_workspace is not None:
            await connection.execute(
                pg_insert(workspaces)
                .values(id=hosted_workspace, name=hosted_workspace)
                .on_conflict_do_nothing(index_elements=[workspaces.c.id])
            )
        if create_local_workspace:
            stmt = select(workspaces.c.id).where(workspaces.c.id == LOCAL_WORKSPACE)
            if (await connection.execute(stmt)).scalar_one_or_none() is None:
                await connection.execute(
                    workspaces.insert().values(id=LOCAL_WORKSPACE, name="Local")
                )


def _current_revision(connection: Connection) -> tuple[str, ...]:
    return MigrationContext.configure(connection).get_current_heads()


async def schema_ready(connection: AsyncConnection) -> bool:
    revisions = await connection.run_sync(_current_revision)
    if revisions != (schema_head(),):
        return False
    if connection.dialect.name == "sqlite":
        wal = (await connection.execute(text("PRAGMA journal_mode"))).scalar_one()
        keys = (await connection.execute(text("PRAGMA foreign_keys"))).scalar_one()
        return bool(wal == "wal" and keys == 1)
    return True


@asynccontextmanager
async def storage(engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:
    try:
        yield engine
    finally:
        await engine.dispose()


class WorkspaceRepository:
    def __init__(self, connection: AsyncConnection, workspace_id: str) -> None:
        self._connection = connection
        self._workspace_id = workspace_id

    async def get(self, requested_id: str) -> WorkspaceView | None:
        result = await self._connection.execute(
            select(workspaces.c.id, workspaces.c.name).where(
                workspaces.c.id == self._workspace_id, workspaces.c.id == requested_id
            )
        )
        row = result.one_or_none()
        if row is None:
            return None
        return WorkspaceView(id=cast(str, row.id), name=cast(str, row.name))


async def local_storage_ready(connection: AsyncConnection) -> bool:
    if not await schema_ready(connection):
        return False
    repository = WorkspaceRepository(connection, LOCAL_WORKSPACE)
    return await repository.get(LOCAL_WORKSPACE) is not None
