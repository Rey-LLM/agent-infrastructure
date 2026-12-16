"""Durable step checkpoints, deterministic offline run replay, and recurring/cron schedules."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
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

from agentos_server.database import (
    approvals,
    jobs,
    run_checkpoints,
    tool_operations,
    workflow_schedules,
)
from agentos_server.diagnostics import emit
from agentos_server.fixture import RELEASE_NOTES, ChecklistModel, StepFailure, evaluate
from agentos_server.run_repository import RunRejected, RunRepository
from agentos_server.scheduler import ACTIVE, RunKey, advance, now_ms
from agentos_server.workflow import compile_workflow
from agentos_server.workflow_repository import WorkflowRepository


class RecoveryError(ValueError):
    def __init__(self, code: str, title: str, status: int = 404) -> None:
        super().__init__(title)
        self.code = code
        self.title = title
        self.status = status


def _parse_cron_field(
    field: str, minimum: int, maximum: int, *, dow: bool = False
) -> frozenset[int]:
    values: set[int] = set()
    for part in field.split(","):
        if not part:
            raise RecoveryError("invalid_cron", "Empty cron list item", 422)
        base, sep, step_raw = part.partition("/")
        step = 1
        if sep:
            if not step_raw.isdigit() or int(step_raw) <= 0:
                raise RecoveryError("invalid_cron", "Invalid cron step value", 422)
            step = int(step_raw)
        if base == "*":
            lo, hi = minimum, maximum
        elif "-" in base:
            lo_s, _, hi_s = base.partition("-")
            if not (lo_s.isdigit() and hi_s.isdigit()):
                raise RecoveryError("invalid_cron", "Invalid cron range", 422)
            lo, hi = int(lo_s), int(hi_s)
        elif base.isdigit():
            lo = int(base)
            hi = maximum if sep else lo
        else:
            raise RecoveryError("invalid_cron", "Invalid cron token", 422)
        upper_bound = 7 if dow else maximum
        if lo < minimum or hi > upper_bound or lo > hi:
            raise RecoveryError("invalid_cron", "Cron field out of range", 422)
        for val in range(lo, hi + 1, step):
            values.add(0 if (dow and val == 7) else val)
    if not values:
        raise RecoveryError("invalid_cron", "Cron field matched no values", 422)
    return frozenset(values)


def parse_cron(
    expr: str,
) -> tuple[frozenset[int], frozenset[int], frozenset[int], frozenset[int], frozenset[int]]:
    parts = expr.strip().split()
    if len(parts) != 5:
        raise RecoveryError("invalid_cron", "Cron expression must have exactly 5 fields", 422)
    return (
        _parse_cron_field(parts[0], 0, 59),
        _parse_cron_field(parts[1], 0, 23),
        _parse_cron_field(parts[2], 1, 31),
        _parse_cron_field(parts[3], 1, 12),
        _parse_cron_field(parts[4], 0, 6, dow=True),
    )


def next_cron_ms(expr: str, after_ms: int) -> int:
    """Compute the next UTC epoch millisecond strictly after after_ms matching a 5-field cron."""
    minutes, hours, doms, months, dows = parse_cron(expr)
    start = datetime.fromtimestamp(after_ms / 1000, tz=UTC).replace(second=0, microsecond=0)
    cursor = start + timedelta(minutes=1)
    limit = cursor + timedelta(days=366 * 4)
    while cursor <= limit:
        if cursor.month not in months:
            if cursor.month == 12:
                cursor = cursor.replace(year=cursor.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                cursor = cursor.replace(month=cursor.month + 1, day=1, hour=0, minute=0)
            continue
        # Python weekday(): Monday=0..Sunday=6; cron dow: Sunday=0, Monday=1..Saturday=6
        cron_dow = (cursor.weekday() + 1) % 7
        if cursor.day not in doms or cron_dow not in dows:
            cursor = (cursor + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cursor.hour not in hours:
            cursor = (cursor + timedelta(hours=1)).replace(minute=0)
            continue
        if cursor.minute not in minutes:
            cursor = cursor + timedelta(minutes=1)
            continue
        return int(cursor.timestamp() * 1000)
    raise RecoveryError(
        "invalid_cron", "Cron expression does not match any date within 4 years", 422
    )


def _compute_next_run(interval_seconds: int | None, cron: str | None, now: int) -> int:
    if cron is not None:
        return next_cron_ms(cron, now)
    assert interval_seconds is not None and interval_seconds > 0
    return now + interval_seconds * 1000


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
            checkpoint_id=checkpoint_id,
        )
        if not created:
            return new_run

        now = await now_ms(self._db)
        key = RunKey(self._workspace, new_run.id)
        # Only restore a closed, successful prefix. A decision and everything
        # depending on it must go through the new run's own approval process.
        retained: set[str] = set()
        nodes = {node.id: node for node in pinned.spec.nodes}
        for name in compile_workflow(pinned.spec).execution_order:
            node = nodes[name]
            if isinstance(node, Approval) or not retained.issuperset(node.depends_on):
                continue
            saved = cp.step_outputs.get(name)
            if cp.step_states.get(name) == "succeeded" and saved is not None:
                retained.add(name)
                await self._db.execute(
                    jobs.update()
                    .where(key.steps, jobs.c.node_id == name)
                    .values(
                        status="succeeded", result=saved.model_dump(mode="json"), available_at=now
                    )
                )
        await advance(self._db, key, pinned.spec, now)
        result = await RunRepository(self._db, self._workspace).get(new_run.id)
        assert result is not None
        return result


async def replay_run(db: AsyncConnection, workspace_id: str, run_id: str) -> ReplayResult:
    """Deterministically replay a persisted run offline with zero side effects."""
    run_view = await RunRepository(db, workspace_id).get(run_id)
    if run_view is None:
        raise RecoveryError("not_found", "Run not found", 404)
    if run_view.status in ACTIVE:
        raise RecoveryError("run_active", "Wait for a terminal run before comparing results", 409)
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
    approved_nodes = set(
        await db.scalars(
            select(approvals.c.node_id).where(
                approvals.c.workspace_id == workspace_id,
                approvals.c.run_id == run_id,
                approvals.c.status == "approved",
            )
        )
    )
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
        rec_row = recorded_by_id.get(node_id)
        rec_status = str(rec_row.status) if rec_row is not None else None
        reason: str | None = None
        if rec_row is None:
            reason = "missing_step"
        elif any(statuses.get(p) == "unavailable" for p in parents):
            reason = "uncaptured_dependency"
        elif rec_status == "cancelled":
            reason = "cancelled_step"
        elif not skip and isinstance(node, FixtureAgent):
            if node.model_route:
                reason = "uncaptured_model_output"
            elif node.memory_query:
                reason = "uncaptured_memory"
            elif node.tools and node.tools[0].startswith(("plugin_", "mcp_")):
                reason = "uncaptured_tool_output"
        if reason:
            statuses[node_id] = "unavailable"
            recorded = (
                FixtureResult.model_validate(rec_row.result).findings
                if rec_row is not None and rec_row.result
                else []
            )
            diffs.append(
                ReplayDiff(
                    node_id=node_id,
                    recorded_findings=recorded,
                    replayed_findings=[],
                    matched=False,
                    reason=reason,
                    recorded_status=rec_status,
                    replayed_status="unavailable",
                )
            )
            continue
        if skip:
            statuses[node_id] = "skipped"
            diffs.append(
                ReplayDiff(
                    node_id=node_id,
                    recorded_findings=[],
                    replayed_findings=[],
                    matched=rec_status == "skipped",
                    recorded_status=rec_status,
                    replayed_status="skipped",
                )
            )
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
            rec_findings = (
                FixtureResult.model_validate(rec_row.result).findings
                if rec_row is not None and rec_row.result is not None
                else []
            )
            same = (
                rec_row is not None
                and rec_row.result is not None
                and FixtureResult.model_validate(rec_row.result) == replayed
                and rec_status == "succeeded"
            )
            diffs.append(
                ReplayDiff(
                    node_id=node_id,
                    recorded_findings=rec_findings,
                    replayed_findings=replayed.findings,
                    matched=same,
                    reason=None if same else "output_or_status_changed",
                    recorded_status=rec_status,
                    replayed_status="succeeded",
                )
            )
        except StepFailure as exc:
            statuses[node_id] = "failed"
            diffs.append(
                ReplayDiff(
                    node_id=node_id,
                    recorded_findings=[],
                    replayed_findings=[],
                    matched=rec_status == "failed"
                    and rec_row is not None
                    and rec_row.error_code == exc.code,
                    reason=exc.code,
                    recorded_status=rec_status,
                    replayed_status="failed",
                )
            )
            children = [n for n in pinned.spec.nodes if node_id in n.depends_on]
            if children and all(isinstance(c, Join) and c.policy == "collect" for c in children):
                outputs[node_id] = FixtureResult(
                    findings=[], model_calls=0, failures={node_id: exc.code}
                )
            else:
                break

    final = outputs.get(pinned.spec.output, FixtureResult(findings=[], model_calls=0))
    incomplete = "unavailable" in statuses.values() or len(diffs) != len(nodes)
    deterministic = (
        not incomplete
        and all(d.matched for d in diffs)
        and (
            run_view.result is None
            or (
                run_view.result.findings == final.findings
                and run_view.result.failures == final.failures
            )
        )
    )
    return ReplayResult(
        run_id=run_id,
        workflow_id=run_view.workflow_id,
        revision=run_view.revision,
        deterministic=deterministic,
        comparison="incomplete" if incomplete else ("match" if deterministic else "different"),
        steps_replayed=sum(d.replayed_status != "unavailable" for d in diffs),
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
        cron_val = row.get("cron_expr")
        interval_raw = int(row["interval_seconds"])
        return ScheduleView.model_validate(
            {
                "id": str(row["id"]),
                "workspace_id": str(row["workspace_id"]),
                "name": str(row["name"]),
                "workflow_id": str(row["workflow_id"]),
                "revision": str(row["revision"]),
                "interval_seconds": None if cron_val else interval_raw,
                "cron": str(cron_val) if cron_val is not None else None,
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
        next_at = _compute_next_run(request.interval_seconds, request.cron, now)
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
                    interval_seconds=request.interval_seconds or 0,
                    cron_expr=request.cron,
                    status=status,
                    run_count=0,
                    max_runs=request.max_runs,
                    next_run_at=next_at,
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

    async def get(self, schedule_id: str, *, lock: bool = False) -> ScheduleView | None:
        query = select(workflow_schedules).where(
            workflow_schedules.c.workspace_id == self._workspace,
            workflow_schedules.c.id == schedule_id,
        )
        if lock:
            query = query.with_for_update()
        row = (await self._db.execute(query)).mappings().one_or_none()
        return self._to_view(dict(row)) if row is not None else None

    async def set_status(self, schedule_id: str, target: ScheduleStatus) -> ScheduleView:
        current = await self.get(schedule_id, lock=True)
        if current is None:
            raise RecoveryError("not_found", "Schedule not found", 404)
        if current.status in {"completed", "cancelled"}:
            raise RecoveryError("schedule_terminal", "Schedule is already terminal", 409)
        now = await now_ms(self._db)
        values: dict[str, Any] = {"status": target}
        if target == "active":
            values["next_run_at"] = _compute_next_run(current.interval_seconds, current.cron, now)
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

    async def trigger_now(self, schedule_id: str, actor_id: str) -> RunView:
        current = await self.get(schedule_id, lock=True)
        if current is None:
            raise RecoveryError("not_found", "Schedule not found", 404)
        if current.status in {"completed", "cancelled"}:
            raise RecoveryError("schedule_terminal", "Schedule is already terminal", 409)
        next_count = current.run_count + 1
        key = f"schedule/{schedule_id}/{next_count}"
        run_view, _ = await RunRepository(self._db, self._workspace).admit(
            RunRequest(workflow_id=current.workflow_id, revision=current.revision),
            actor_id,
            key,
        )
        done = current.max_runs is not None and next_count >= current.max_runs
        next_status: ScheduleStatus = "completed" if done else current.status
        await self._db.execute(
            workflow_schedules.update()
            .where(
                workflow_schedules.c.workspace_id == self._workspace,
                workflow_schedules.c.id == schedule_id,
            )
            .values(run_count=next_count, status=next_status, last_run_id=run_view.id)
        )
        return run_view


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
        # Slash is excluded from external Idempotency-Key values.
        key = f"schedule/{schedule_id}/{next_count}"
        try:
            run_view, _ = await RunRepository(db, workspace).admit(
                RunRequest(workflow_id=str(row["workflow_id"]), revision=str(row["revision"])),
                str(row["actor_id"]),
                key,
            )
        except RunRejected as exc:
            # Keep the slot available and let other tenants dispatch this tick.
            update = workflow_schedules.update().where(
                workflow_schedules.c.workspace_id == workspace,
                workflow_schedules.c.id == schedule_id,
            )
            if exc.code == "queue_full":
                await db.execute(update.values(next_run_at=now + 1000))
            else:
                await db.execute(update.values(status="paused"))
                emit("schedule_paused")
            continue
        max_runs = row["max_runs"]
        done = max_runs is not None and next_count >= int(max_runs)
        next_status: ScheduleStatus = "completed" if done else "active"
        cron_val = row.get("cron_expr")
        next_at = _compute_next_run(
            None if cron_val else int(row["interval_seconds"]),
            str(cron_val) if cron_val is not None else None,
            now,
        )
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
                next_run_at=next_at,
            )
        )
        dispatched.append(run_view.id)
    return dispatched


async def schedule_loop(engine: AsyncEngine, stop: asyncio.Event, wake: asyncio.Event) -> None:
    while not stop.is_set():
        delay = 0.5
        try:
            async with engine.begin() as db:
                dispatched = await tick_schedules(db)
            if dispatched:
                wake.set()
                delay = 0.05
        except SQLAlchemyError:
            emit("database_unavailable")
            delay = 1.0
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
