"""Transactional admission, processing, and inspection of fixture runs."""

from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from agentos.runs import RunEvent, RunRequest, RunView
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from agentos_server.database import audit_records, run_events, runs, workspaces
from agentos_server.scheduler import ACTIVE, RunKey
from agentos_server.workflow_repository import WorkflowRepository

QUEUE_LIMIT = 64
FailureCode = Literal["idempotency_conflict", "queue_full", "workflow_not_found", "run_terminal"]


class RunRejected(ValueError):
    def __init__(self, code: FailureCode) -> None:
        super().__init__(code)
        self.code = code


def _timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class RunRepository:
    def __init__(self, connection: AsyncConnection, workspace_id: str) -> None:
        self._connection = connection
        self._workspace_id = workspace_id

    async def _previous(
        self, request: RunRequest, actor_id: str, key: str, checkpoint_id: str | None
    ) -> RunView | None:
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
        # A fork shares the admission key namespace but must match its exact source.
        origin = await self._connection.scalar(
            select(audit_records.c.revision).where(
                audit_records.c.workspace_id == self._workspace_id,
                audit_records.c.id == row["id"],
                audit_records.c.action == "run.forked",
            )
        )
        if (
            row["workflow_id"] != request.workflow_id
            or row["revision"] != request.revision
            or origin != checkpoint_id
        ):
            raise RunRejected("idempotency_conflict")
        return RunView.model_validate(row)

    async def admit(
        self, request: RunRequest, actor_id: str, key: str, *, checkpoint_id: str | None = None
    ) -> tuple[RunView, bool]:
        if self._connection.dialect.name == "postgresql":
            # Serialize the bounded queue count and reservation within one workspace.
            await self._connection.execute(
                select(workspaces.c.id)
                .where(workspaces.c.id == self._workspace_id)
                .with_for_update()
            )
        prior = await self._previous(request, actor_id, key, checkpoint_id)
        if prior is not None:
            return prior, False
        workflow = WorkflowRepository(self._connection, self._workspace_id)
        pinned = await workflow.get(request.workflow_id, request.revision)
        if pinned is None:
            raise RunRejected("workflow_not_found")
        queued = await self._connection.scalar(
            select(func.count())
            .select_from(runs)
            .where(runs.c.workspace_id == self._workspace_id, runs.c.status.in_(ACTIVE))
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
            prior = await self._previous(request, actor_id, key, checkpoint_id)
            if prior is None:
                raise RuntimeError("An idempotent run disappeared during admission.")
            return prior, False
        if checkpoint_id is not None:
            await self._connection.execute(
                audit_records.insert().values(
                    workspace_id=self._workspace_id,
                    id=run_id,
                    actor_id=actor_id,
                    action="run.forked",
                    resource_id=run_id,
                    revision=checkpoint_id,
                    timestamp=_timestamp(),
                )
            )
        key_scope = RunKey(self._workspace_id, run_id)
        await key_scope.enqueue(self._connection, pinned.spec)
        await key_scope.event(self._connection, "run.queued")
        return RunView(id=run_id, status="queued", **request.model_dump()), True

    async def get(self, run_id: str) -> RunView | None:
        result = await self._connection.execute(
            select(runs).where(runs.c.workspace_id == self._workspace_id, runs.c.id == run_id)
        )
        row = result.mappings().one_or_none()
        return RunView.model_validate(row) if row is not None else None

    async def list_runs(self, limit: int = 50) -> list[RunView]:
        result = await self._connection.execute(
            select(runs)
            .where(runs.c.workspace_id == self._workspace_id)
            .order_by(runs.c.created_at.desc(), runs.c.id)
            .limit(max(1, min(limit, 200)))
        )
        return [RunView.model_validate(row) for row in result.mappings()]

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
                runs.c.status.in_(ACTIVE),
            )
            .values(status="cancelled")
            .returning(runs)
        )
        row = updated.mappings().one_or_none()
        if row is not None:
            scope = RunKey(self._workspace_id, run_id)
            await scope.stop_jobs(self._connection)
            await scope.event(self._connection, "run.cancelled")
            return RunView.model_validate(row)
        view = await self.get(run_id)
        if view is not None and view.status != "cancelled":
            raise RunRejected("run_terminal")
        return view
