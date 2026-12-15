"""Transactional admission, processing, and inspection of fixture runs."""

from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from agentos.runs import FixtureResult, RunEvent, RunEventType, RunRequest, RunView
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from agentos_server.database import run_events, runs, workspaces
from agentos_server.fixture import execute_fixture
from agentos_server.workflow import InvalidWorkflow
from agentos_server.workflow_repository import WorkflowRepository

QUEUE_LIMIT = 64
FailureCode = Literal["idempotency_conflict", "queue_full", "workflow_not_found", "run_terminal"]


class RunRejected(ValueError):
    def __init__(self, code: FailureCode) -> None:
        super().__init__(code)
        self.code = code


def _timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


async def _record_event(
    connection: AsyncConnection,
    workspace_id: str,
    run_id: str,
    sequence: int,
    event_type: RunEventType,
) -> None:
    await connection.execute(
        run_events.insert().values(
            workspace_id=workspace_id,
            run_id=run_id,
            run_seq=sequence,
            event_id=uuid4().hex,
            type=event_type,
            timestamp=_timestamp(),
            correlation_id=run_id,
        )
    )


class RunRepository:
    def __init__(self, connection: AsyncConnection, workspace_id: str) -> None:
        self._connection = connection
        self._workspace_id = workspace_id

    async def _previous(self, request: RunRequest, actor_id: str, key: str) -> RunView | None:
        result = await self._connection.execute(
            select(runs).where(
                runs.c.workspace_id == self._workspace_id,
                runs.c.actor_id == actor_id,
                runs.c.idempotency_key == key,
            )
        )
        row = result.mappings().one_or_none()
        if row is None:
            return None
        if row["workflow_id"] != request.workflow_id or row["revision"] != request.revision:
            raise RunRejected("idempotency_conflict")
        return RunView.model_validate(row)

    async def admit(self, request: RunRequest, actor_id: str, key: str) -> tuple[RunView, bool]:
        if self._connection.dialect.name == "postgresql":
            # Serialize the bounded queue count and reservation within one workspace.
            await self._connection.execute(
                select(workspaces.c.id)
                .where(workspaces.c.id == self._workspace_id)
                .with_for_update()
            )
        prior = await self._previous(request, actor_id, key)
        if prior is not None:
            return prior, False
        workflow = WorkflowRepository(self._connection, self._workspace_id)
        if await workflow.get(request.workflow_id, request.revision) is None:
            raise RunRejected("workflow_not_found")
        queued = await self._connection.scalar(
            select(func.count())
            .select_from(runs)
            .where(runs.c.workspace_id == self._workspace_id, runs.c.status == "queued")
        )
        if queued is not None and queued >= QUEUE_LIMIT:
            raise RunRejected("queue_full")
        run_id = uuid4().hex
        insert = sqlite_insert if self._connection.dialect.name == "sqlite" else postgres_insert
        statement = (
            insert(runs)
            .values(
                workspace_id=self._workspace_id,
                id=run_id,
                workflow_id=request.workflow_id,
                revision=request.revision,
                actor_id=actor_id,
                idempotency_key=key,
                status="queued",
                created_at=_timestamp(),
            )
            .on_conflict_do_nothing(index_elements=["workspace_id", "actor_id", "idempotency_key"])
            .returning(runs.c.id)
        )
        if (await self._connection.execute(statement)).scalar_one_or_none() is None:
            prior = await self._previous(request, actor_id, key)
            if prior is None:
                raise RuntimeError("An idempotent run disappeared during admission.")
            return prior, False
        await _record_event(self._connection, self._workspace_id, run_id, 1, "run.queued")
        return RunView(id=run_id, status="queued", **request.model_dump()), True

    async def get(self, run_id: str) -> RunView | None:
        result = await self._connection.execute(
            select(runs).where(runs.c.workspace_id == self._workspace_id, runs.c.id == run_id)
        )
        row = result.mappings().one_or_none()
        return RunView.model_validate(row) if row is not None else None

    async def events(self, run_id: str) -> list[RunEvent]:
        result = await self._connection.execute(
            select(run_events)
            .where(run_events.c.workspace_id == self._workspace_id, run_events.c.run_id == run_id)
            .order_by(run_events.c.run_seq)
        )
        return [RunEvent.model_validate(row) for row in result.mappings()]

    async def cancel(self, run_id: str) -> RunView | None:
        updated = await self._connection.execute(
            runs.update()
            .where(
                runs.c.workspace_id == self._workspace_id,
                runs.c.id == run_id,
                runs.c.status == "queued",
            )
            .values(status="cancelled")
            .returning(runs)
        )
        row = updated.mappings().one_or_none()
        if row is not None:
            await _record_event(self._connection, self._workspace_id, run_id, 2, "run.cancelled")
            return RunView.model_validate(row)
        view = await self.get(run_id)
        if view is not None and view.status != "cancelled":
            raise RunRejected("run_terminal")
        return view


async def process_fixture(connection: AsyncConnection) -> bool:
    # Fixture work is pure and bounded, allowing claim and completion in one short transaction.
    row = (
        await connection.execute(
            select(runs.c.workspace_id, runs.c.id, runs.c.workflow_id, runs.c.revision)
            .where(runs.c.status == "queued")
            .order_by(runs.c.created_at, runs.c.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
    ).one_or_none()
    if row is None:
        return False
    workspace_id, run_id, workflow_id, revision = row
    workflow = WorkflowRepository(connection, workspace_id)
    result: FixtureResult | None = None
    try:
        pinned = await workflow.get(workflow_id, revision)
        if pinned is not None:
            result = execute_fixture(pinned.spec, pinned.revision)
    except (InvalidWorkflow, ValidationError):
        pass
    event_type: RunEventType
    if result is None:
        status, event_type, error = "failed", "run.failed", "invalid_fixture"
    else:
        status, event_type, error = "succeeded", "run.succeeded", None
    changed = await connection.execute(
        runs.update()
        .where(runs.c.workspace_id == workspace_id, runs.c.id == run_id, runs.c.status == "queued")
        .values(
            status=status,
            result=result.model_dump(mode="json") if result else None,
            error_code=error,
        )
        .returning(runs.c.id)
    )
    if changed.scalar_one_or_none() is not None:
        await _record_event(connection, workspace_id, run_id, 2, event_type)
    return True
