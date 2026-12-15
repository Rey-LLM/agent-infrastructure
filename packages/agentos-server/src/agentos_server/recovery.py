"""Durable step checkpoints, deterministic offline run replay, and recurring schedules."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from agentos.recovery import (
    CheckpointView,
    ReplayDiff,
    ReplayResult,
    ScheduleCreate,
    ScheduleStatus,
    ScheduleView,
)
from agentos.runs import FixtureResult, RunRequest, RunView
from agentos.tools import ToolOutput
from agentos.workflows import Approval, FixtureAgent, Join
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from agentos_server.database import jobs, run_checkpoints, tool_operations, workflow_schedules
from agentos_server.diagnostics import emit
from agentos_server.fixture import RELEASE_NOTES, ChecklistModel, StepFailure, evaluate
from agentos_server.run_repository import RunRepository
from agentos_server.scheduler import RunKey, now_ms
from agentos_server.workflow import compile_workflow
from agentos_server.workflow_repository import WorkflowRepository


class RecoveryError(ValueError):
    def __init__(self, code: str, title: str, status: int = 404) -> None:
        super().__init__(title)
        self.code = code
        self.title = title
        self.status = status


class _ReplayApprovals:
    def __init__(self, approved_nodes: set[str]) -> None:
        self._approved = approved_nodes

    def authorized(self, node: Approval) -> bool:
        return node.id in self._approved


async def capture_checkpoint(
    db: AsyncConnection,
    key: RunKey,
    node_id: str,
    fence: int,
    status: str,
    now: int,
) -> CheckpointView:
    rows = (await db.execute(select(jobs).where(key.steps).order_by(jobs.c.position))).all()
    step_states = {str(r.node_id): str(r.status) for r in rows}
    step_outputs: dict[str, Any] = {str(r.node_id): r.result for r in rows if r.result is not None}
    checkpoint_id = uuid4().hex
    await db.execute(
        run_checkpoints.insert().values(
            workspace_id=key.workspace,
            id=checkpoint_id,
            run_id=key.run_id,
            node_id=node_id,
            fence=fence,
            status=status,
            step_states=step_states,
            step_outputs=step_outputs,
            created_at=now,
        )
    )
    return CheckpointView(
        id=checkpoint_id,
        workspace_id=key.workspace,
        run_id=key.run_id,
        node_id=node_id,
        fence=fence,
        status=status,
        step_states=step_states,
        step_outputs={k: FixtureResult.model_validate(v) for k, v in step_outputs.items()},
        created_at=now,
    )


class CheckpointRepository:
    def __init__(self, db: AsyncConnection, workspace_id: str) -> None:
        self._db = db
        self._workspace = workspace_id

    @staticmethod
    def _to_view(row: dict[str, Any]) -> CheckpointView:
        return CheckpointView(
            id=str(row["id"]),
            workspace_id=str(row["workspace_id"]),
            run_id=str(row["run_id"]),
            node_id=str(row["node_id"]),
            fence=int(row["fence"]),
            status=str(row["status"]),
            step_states={str(k): str(v) for k, v in row["step_states"].items()},
            step_outputs={
                str(k): FixtureResult.model_validate(v) for k, v in row["step_outputs"].items()
            },
            created_at=int(row["created_at"]),
        )

    async def list_for_run(self, run_id: str) -> list[CheckpointView]:
        rows = (
            await self._db.execute(
                select(run_checkpoints)
                .where(
                    run_checkpoints.c.workspace_id == self._workspace,
                    run_checkpoints.c.run_id == run_id,
                )
                .order_by(run_checkpoints.c.created_at, run_checkpoints.c.id)
            )
        ).mappings()
        return [self._to_view(dict(row)) for row in rows]

    async def get(self, checkpoint_id: str) -> CheckpointView | None:
        row = (
            (
                await self._db.execute(
                    select(run_checkpoints).where(
                        run_checkpoints.c.workspace_id == self._workspace,
                        run_checkpoints.c.id == checkpoint_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return self._to_view(dict(row)) if row is not None else None

    async def fork(self, checkpoint_id: str, actor_id: str, idempotency_key: str) -> RunView:
        cp = await self.get(checkpoint_id)
        if cp is None:
            raise RecoveryError("not_found", "Checkpoint not found", 404)
        source_run = await RunRepository(self._db, self._workspace).get(cp.run_id)
        if source_run is None:
            raise RecoveryError("not_found", "Source run not found", 404)
        pinned = await WorkflowRepository(self._db, self._workspace).get(
            source_run.workflow_id, source_run.revision
        )
        if pinned is None:
            raise RecoveryError("workflow_not_found", "Workflow revision not found", 404)
        new_run, created = await RunRepository(self._db, self._workspace).admit(
            RunRequest(workflow_id=source_run.workflow_id, revision=source_run.revision),
            actor_id,
            idempotency_key,
        )
        if not created:
            return new_run

        # Restore succeeded upstream nodes from checkpoint and mark immediately ready children.
        now = await now_ms(self._db)
        key = RunKey(self._workspace, new_run.id)
        restored_states: dict[str, str] = {}
        for node in pinned.spec.nodes:
            saved_state = cp.step_states.get(node.id)
            saved_output = cp.step_outputs.get(node.id)
            if saved_state == "succeeded" and saved_output is not None:
                restored_states[node.id] = "succeeded"
                await self._db.execute(
                    jobs.update()
                    .where(key.steps, jobs.c.node_id == node.id)
                    .values(
                        status="succeeded",
                        result=saved_output.model_dump(mode="json"),
                        available_at=now,
                    )
                )
            elif saved_state == "skipped":
                restored_states[node.id] = "skipped"
                await self._db.execute(
                    jobs.update()
                    .where(key.steps, jobs.c.node_id == node.id)
                    .values(status="skipped", available_at=now)
                )
            else:
                restored_states[node.id] = "pending"

        for node in pinned.spec.nodes:
            if restored_states[node.id] != "pending":
                continue
            parents_done = all(
                restored_states.get(p) in {"succeeded", "skipped"} for p in node.depends_on
            )
            target_status = "ready" if parents_done else "blocked"
            await self._db.execute(
                jobs.update()
                .where(key.steps, jobs.c.node_id == node.id)
                .values(status=target_status, available_at=now)
            )
        return new_run


async def replay_run(db: AsyncConnection, workspace_id: str, run_id: str) -> ReplayResult:
    """Deterministically replay a persisted run offline with zero side effects."""
    run_view = await RunRepository(db, workspace_id).get(run_id)
    if run_view is None:
        raise RecoveryError("not_found", "Run not found", 404)
    pinned = await WorkflowRepository(db, workspace_id).get(run_view.workflow_id, run_view.revision)
    if pinned is None:
        raise RecoveryError("workflow_not_found", "Workflow revision not found", 404)

    plan = compile_workflow(pinned.spec)
    nodes = {node.id: node for node in pinned.spec.nodes}
    key = RunKey(workspace_id, run_id)
    recorded_rows = (
        await db.execute(select(jobs).where(key.steps).order_by(jobs.c.position))
    ).all()
    recorded_by_id = {str(row.node_id): row for row in recorded_rows}
    approved_nodes = {
        str(row.node_id)
        for row in recorded_rows
        if isinstance(nodes.get(str(row.node_id)), Approval) and row.status == "succeeded"
    }
    tool_rows = (
        await db.execute(
            select(tool_operations).where(
                tool_operations.c.workspace_id == workspace_id,
                tool_operations.c.run_id == run_id,
            )
        )
    ).all()

    model = ChecklistModel()
    outputs: dict[str, FixtureResult] = {}
    statuses: dict[str, str] = {}
    diffs: list[ReplayDiff] = []
    side_effects_suppressed = 0

    for node_id in plan.execution_order:
        node = nodes[node_id]
        parents = node.depends_on
        parent_outputs = [outputs[p] for p in parents if p in outputs]
        missing = any(not f.present for out in parent_outputs for f in out.findings)
        skip = (
            (bool(parents) and all(statuses.get(p) == "skipped" for p in parents))
            or (node.when == "any_missing" and not missing)
            or (node.when == "all_present" and missing)
        )
        if skip:
            statuses[node_id] = "skipped"
            continue

        tool_out: ToolOutput | None = None
        if isinstance(node, FixtureAgent) and node.tools:
            side_effects_suppressed += 1
            tool_out = ToolOutput(notes=RELEASE_NOTES)

        try:
            replayed = await evaluate(
                node,
                parent_outputs,
                model,
                remaining_tools=1 if isinstance(node, FixtureAgent) else 0,
                approvals=_ReplayApprovals(approved_nodes),
                tool_output=tool_out,
            )
            outputs[node_id] = replayed
            statuses[node_id] = "succeeded"
            rec_row = recorded_by_id.get(node_id)
            rec_findings = (
                FixtureResult.model_validate(rec_row.result).findings
                if rec_row is not None and rec_row.result is not None
                else []
            )
            diffs.append(
                ReplayDiff(
                    node_id=node_id,
                    recorded_findings=rec_findings,
                    replayed_findings=replayed.findings,
                    matched=rec_findings == replayed.findings,
                )
            )
        except StepFailure as exc:
            statuses[node_id] = "failed"
            children = [n for n in pinned.spec.nodes if node_id in n.depends_on]
            if children and all(isinstance(c, Join) and c.policy == "collect" for c in children):
                outputs[node_id] = FixtureResult(
                    findings=[], model_calls=0, failures={node_id: exc.code}
                )
            else:
                break

    final = outputs.get(pinned.spec.output, FixtureResult(findings=[], model_calls=0))
    deterministic = all(d.matched for d in diffs) and (
        run_view.result is None or run_view.result.findings == final.findings
    )
    return ReplayResult(
        run_id=run_id,
        workflow_id=run_view.workflow_id,
        revision=run_view.revision,
        deterministic=deterministic,
        steps_replayed=len(diffs),
        side_effects_suppressed=max(side_effects_suppressed, len(tool_rows)),
        recorded_status=run_view.status,
        diffs=diffs,
        replayed_findings=final.findings,
    )


class ScheduleRepository:
    def __init__(self, db: AsyncConnection, workspace_id: str) -> None:
        self._db = db
        self._workspace = workspace_id

    @staticmethod
    def _to_view(row: dict[str, Any]) -> ScheduleView:
        return ScheduleView.model_validate(
            {
                "id": str(row["id"]),
                "workspace_id": str(row["workspace_id"]),
                "name": str(row["name"]),
                "workflow_id": str(row["workflow_id"]),
                "revision": str(row["revision"]),
                "interval_seconds": int(row["interval_seconds"]),
                "status": row["status"],
                "run_count": int(row["run_count"]),
                "max_runs": row["max_runs"],
                "next_run_at": int(row["next_run_at"]),
                "last_run_id": row["last_run_id"],
                "created_at": int(row["created_at"]),
            }
        )

    async def create(self, request: ScheduleCreate, actor_id: str) -> ScheduleView:
        pinned = await WorkflowRepository(self._db, self._workspace).get(
            request.workflow_id, request.revision
        )
        if pinned is None:
            raise RecoveryError("workflow_not_found", "Workflow revision not found", 404)
        now = await now_ms(self._db)
        schedule_id = uuid4().hex
        status: ScheduleStatus = "active" if request.enabled else "paused"
        try:
            await self._db.execute(
                workflow_schedules.insert().values(
                    workspace_id=self._workspace,
                    id=schedule_id,
                    name=request.name,
                    workflow_id=request.workflow_id,
                    revision=request.revision,
                    actor_id=actor_id,
                    interval_seconds=request.interval_seconds,
                    status=status,
                    run_count=0,
                    max_runs=request.max_runs,
                    next_run_at=now + request.interval_seconds * 1000,
                    last_run_id=None,
                    created_at=now,
                )
            )
        except IntegrityError:
            raise RecoveryError("schedule_exists", "Schedule name already exists", 409) from None
        created = await self.get(schedule_id)
        assert created is not None
        return created

    async def list(self) -> list[ScheduleView]:
        rows = (
            await self._db.execute(
                select(workflow_schedules)
                .where(workflow_schedules.c.workspace_id == self._workspace)
                .order_by(workflow_schedules.c.created_at.desc(), workflow_schedules.c.id)
            )
        ).mappings()
        return [self._to_view(dict(row)) for row in rows]

    async def get(self, schedule_id: str) -> ScheduleView | None:
        row = (
            (
                await self._db.execute(
                    select(workflow_schedules).where(
                        workflow_schedules.c.workspace_id == self._workspace,
                        workflow_schedules.c.id == schedule_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return self._to_view(dict(row)) if row is not None else None

    async def set_status(self, schedule_id: str, target: ScheduleStatus) -> ScheduleView:
        current = await self.get(schedule_id)
        if current is None:
            raise RecoveryError("not_found", "Schedule not found", 404)
        if current.status in {"completed", "cancelled"}:
            raise RecoveryError("schedule_terminal", "Schedule is already terminal", 409)
        now = await now_ms(self._db)
        values: dict[str, Any] = {"status": target}
        if target == "active":
            values["next_run_at"] = now + current.interval_seconds * 1000
        await self._db.execute(
            workflow_schedules.update()
            .where(
                workflow_schedules.c.workspace_id == self._workspace,
                workflow_schedules.c.id == schedule_id,
            )
            .values(**values)
        )
        updated = await self.get(schedule_id)
        assert updated is not None
        return updated


async def tick_schedules(db: AsyncConnection) -> list[str]:
    """Dispatch due active workflow schedules idempotently under row locks."""
    now = await now_ms(db)
    due = (
        (
            await db.execute(
                select(workflow_schedules)
                .where(
                    workflow_schedules.c.status == "active",
                    workflow_schedules.c.next_run_at <= now,
                )
                .order_by(workflow_schedules.c.next_run_at, workflow_schedules.c.id)
                .limit(8)
                .with_for_update(skip_locked=True)
            )
        )
        .mappings()
        .all()
    )
    dispatched: list[str] = []
    for row in due:
        workspace = str(row["workspace_id"])
        schedule_id = str(row["id"])
        next_count = int(row["run_count"]) + 1
        key = f"sched-{schedule_id[:16]}-{next_count}"
        run_view, _ = await RunRepository(db, workspace).admit(
            RunRequest(workflow_id=str(row["workflow_id"]), revision=str(row["revision"])),
            str(row["actor_id"]),
            key,
        )
        max_runs = row["max_runs"]
        done = max_runs is not None and next_count >= int(max_runs)
        next_status: ScheduleStatus = "completed" if done else "active"
        await db.execute(
            workflow_schedules.update()
            .where(
                workflow_schedules.c.workspace_id == workspace,
                workflow_schedules.c.id == schedule_id,
            )
            .values(
                run_count=next_count,
                status=next_status,
                last_run_id=run_view.id,
                next_run_at=now + int(row["interval_seconds"]) * 1000,
            )
        )
        dispatched.append(run_view.id)
    return dispatched


async def schedule_loop(engine: AsyncEngine, stop: asyncio.Event) -> None:
    while not stop.is_set():
        delay = 0.5
        try:
            async with engine.begin() as db:
                if await tick_schedules(db):
                    delay = 0.05
        except SQLAlchemyError:
            emit("database_unavailable")
            delay = 1.0
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
    _ = datetime.now(UTC)
