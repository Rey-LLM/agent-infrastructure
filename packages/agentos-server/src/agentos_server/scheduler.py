"""Short, run-serialized transitions for pure fixture jobs.

All mutations acquire the run row first. PostgreSQL skips busy runs at claim time.
SQLite uses the local profile's serialized writer. Times are epoch milliseconds.
"""

import time
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from agentos.runs import AttemptView, FixtureResult, RunEventType, StepView
from agentos.workflows import Approval, FixtureAgent, Join, Node, WorkflowSpec
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql.elements import ColumnElement

from agentos_server import broker
from agentos_server.database import approvals, attempts, jobs, run_events, runs, tool_operations
from agentos_server.fixture import StepFailure
from agentos_server.workflow import InvalidWorkflow, compile_workflow
from agentos_server.workflow_repository import WorkflowRepository

ACTIVE = ("queued", "running", "waiting_approval")
PENDING = ("blocked", "ready", "claimed", "waiting_approval")
LEASE_MS = 3000


async def now_ms(db: AsyncConnection) -> int:
    if db.dialect.name == "postgresql":
        return int(
            (
                await db.execute(
                    text("select floor(extract(epoch from clock_timestamp()) * 1000)::bigint")
                )
            ).scalar_one()
        )
    return time.time_ns() // 1_000_000


@dataclass(frozen=True)
class RunKey:
    workspace: str
    run_id: str

    @property
    def run(self) -> ColumnElement[bool]:
        return and_(runs.c.workspace_id == self.workspace, runs.c.id == self.run_id)

    @property
    def steps(self) -> ColumnElement[bool]:
        return and_(jobs.c.workspace_id == self.workspace, jobs.c.run_id == self.run_id)

    @property
    def history(self) -> ColumnElement[bool]:
        return and_(attempts.c.workspace_id == self.workspace, attempts.c.run_id == self.run_id)

    async def event(
        self,
        db: AsyncConnection,
        kind: RunEventType,
        node: str | None = None,
        fence: int | None = None,
    ) -> None:
        from datetime import UTC, datetime

        last = await db.scalar(
            select(func.max(run_events.c.run_seq)).where(
                run_events.c.workspace_id == self.workspace, run_events.c.run_id == self.run_id
            )
        )
        await db.execute(
            run_events.insert().values(
                workspace_id=self.workspace,
                run_id=self.run_id,
                run_seq=(last or 0) + 1,
                event_id=uuid4().hex,
                type=kind,
                node_id=node,
                fence=fence,
                timestamp=datetime.now(UTC).isoformat(timespec="milliseconds"),
                correlation_id=self.run_id,
            )
        )

    async def enqueue(self, db: AsyncConnection, spec: WorkflowSpec) -> None:
        now = await now_ms(db)
        plan = compile_workflow(spec)
        nodes = {node.id: node for node in spec.nodes}
        await db.execute(
            jobs.insert(),
            [
                dict(
                    workspace_id=self.workspace,
                    run_id=self.run_id,
                    node_id=name,
                    position=index,
                    status="blocked" if nodes[name].depends_on else "ready",
                    fence=0,
                    available_at=now,
                    deadline=now + spec.timeout_seconds * 1000,
                )
                for index, name in enumerate(plan.execution_order)
            ],
        )

    async def stop_jobs(self, db: AsyncConnection) -> None:
        now = await now_ms(db)
        await broker.interrupt(db, broker.scope(self), now, "run_stopped")
        await db.execute(
            approvals.update()
            .where(
                approvals.c.workspace_id == self.workspace,
                approvals.c.run_id == self.run_id,
                approvals.c.status == "pending",
            )
            .values(status="cancelled", decided_at=now, reason="run_stopped")
        )
        await db.execute(
            jobs.update()
            .where(self.steps, jobs.c.status.in_(PENDING))
            .values(status="cancelled", owner=None)
        )
        await db.execute(
            attempts.update()
            .where(self.history, attempts.c.status == "claimed")
            .values(status="cancelled", finished_at=now)
        )

    async def fail(self, db: AsyncConnection, error: str) -> None:
        await self.stop_jobs(db)
        await db.execute(runs.update().where(self.run).values(status="failed", error_code=error))
        await self.event(db, "run.failed")

    async def inspect(self, db: AsyncConnection) -> list[StepView]:
        rows = await db.execute(select(jobs).where(self.steps).order_by(jobs.c.position))
        steps = {
            row.node_id: StepView.model_validate(dict(row._mapping), from_attributes=True)
            for row in rows
        }
        for attempt in (
            await db.execute(select(attempts).where(self.history).order_by(attempts.c.fence))
        ).mappings():
            steps[attempt["node_id"]].attempts.append(AttemptView.model_validate(attempt))
        return list(steps.values())


@dataclass(frozen=True)
class Claim:
    key: RunKey
    node: Node
    owner: str
    fence: int
    spec: WorkflowSpec
    inputs: list[FixtureResult]
    remaining_tools: int
    actor_id: str

    async def lock(self, db: AsyncConnection) -> int | None:
        active = await db.scalar(
            select(runs.c.id).where(self.key.run, runs.c.status.in_(ACTIVE)).with_for_update()
        )
        if active is None:
            return None
        now = await now_ms(db)
        valid = await db.scalar(
            select(jobs.c.node_id).where(
                self.key.steps,
                jobs.c.node_id == self.node.id,
                jobs.c.status == "claimed",
                jobs.c.owner == self.owner,
                jobs.c.fence == self.fence,
                jobs.c.available_at > now,
                jobs.c.deadline > now,
            )
        )
        return now if valid else None

    async def reserve(self, db: AsyncConnection) -> bool:
        """Fence the final dispatch and charge each attempt before calling the model."""
        now = await self.lock(db)
        if now is None:
            return False
        if not isinstance(self.node, FixtureAgent):
            return True
        used_models, used_tools = await usage(db, self.key)
        if (
            used_models >= self.spec.max_model_calls
            or used_tools + len(self.node.tools) > self.spec.max_tool_calls
        ):
            await self.key.fail(db, "budget_exhausted")
            return False
        charged = await db.execute(
            attempts.update()
            .where(
                self.key.history,
                attempts.c.node_id == self.node.id,
                attempts.c.fence == self.fence,
                attempts.c.model_calls == 0,
            )
            .values(model_calls=1, tool_calls=len(self.node.tools))
            .returning(attempts.c.node_id)
        )
        if charged.scalar_one_or_none() is None:
            return False
        await broker.hold(db, self, now)
        return True

    async def renew(self, db: AsyncConnection) -> bool:
        now = await self.lock(db)
        if now is None:
            return False
        await db.execute(
            jobs.update()
            .where(self.key.steps, jobs.c.node_id == self.node.id)
            .values(available_at=now + LEASE_MS)
        )
        return True


async def usage(db: AsyncConnection, key: RunKey) -> tuple[int, int]:
    row = (
        await db.execute(
            select(func.sum(attempts.c.model_calls), func.sum(attempts.c.tool_calls)).where(
                key.history
            )
        )
    ).one()
    return int(row[0] or 0), int(row[1] or 0)


async def claim(db: AsyncConnection, owner: str) -> Claim | None:
    now = await now_ms(db)
    scope = and_(jobs.c.workspace_id == runs.c.workspace_id, jobs.c.run_id == runs.c.id)
    due = (
        select(jobs.c.node_id)
        .where(
            scope,
            or_(
                jobs.c.deadline <= now,
                and_(jobs.c.status.in_(("ready", "claimed")), jobs.c.available_at <= now),
            ),
        )
        .exists()
    )
    expired_approval = (
        select(approvals.c.id)
        .where(
            approvals.c.workspace_id == runs.c.workspace_id,
            approvals.c.run_id == runs.c.id,
            approvals.c.status == "pending",
            approvals.c.expires_at <= now,
        )
        .exists()
    )
    legacy = ~select(jobs.c.node_id).where(scope).exists()
    row = (
        await db.execute(
            select(runs)
            .where(runs.c.status.in_(ACTIVE), or_(due, expired_approval, legacy))
            .order_by(runs.c.created_at, runs.c.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
    ).first()
    if row is None:
        return None
    key = RunKey(row.workspace_id, row.id)
    try:
        pinned = await WorkflowRepository(db, key.workspace).get(row.workflow_id, row.revision)
        if pinned is None or compile_workflow(pinned.spec).revision != row.revision:
            raise InvalidWorkflow("revision_mismatch", "Invalid pinned revision")
    except (ValidationError, InvalidWorkflow):
        await key.fail(db, "invalid_fixture")
        return None
    spec = pinned.spec
    if not await db.scalar(select(jobs.c.node_id).where(key.steps).limit(1)):
        await key.enqueue(db, spec)
    now = await now_ms(db)
    expired_nodes = list(
        await db.scalars(
            select(approvals.c.node_id).where(
                approvals.c.workspace_id == key.workspace,
                approvals.c.run_id == key.run_id,
                approvals.c.status == "pending",
                approvals.c.expires_at <= now,
            )
        )
    )
    if expired_nodes:
        await db.execute(
            approvals.update()
            .where(
                approvals.c.workspace_id == key.workspace,
                approvals.c.run_id == key.run_id,
                approvals.c.node_id.in_(expired_nodes),
                approvals.c.status == "pending",
            )
            .values(status="expired", decided_at=now, reason="approval_expired")
        )
        await db.execute(
            jobs.update()
            .where(
                key.steps,
                jobs.c.node_id.in_(expired_nodes),
                jobs.c.status == "waiting_approval",
            )
            .values(status="ready", available_at=now)
        )
        for node_name in expired_nodes:
            await key.event(db, "approval.expired", node_name)
    rows = (await db.execute(select(jobs).where(key.steps).order_by(jobs.c.position))).all()
    if rows[0].deadline <= now:
        await key.fail(db, "deadline_exceeded")
        return None
    job = next(
        (j for j in rows if j.status in ("ready", "claimed") and j.available_at <= now), None
    )
    if job is None:
        return None
    if job.status == "claimed":
        await broker.interrupt(
            db,
            and_(
                broker.scope(key),
                tool_operations.c.node_id == job.node_id,
                tool_operations.c.fence == job.fence,
            ),
            now,
            "lease_expired",
        )
        await db.execute(
            attempts.update()
            .where(key.history, attempts.c.node_id == job.node_id, attempts.c.fence == job.fence)
            .values(status="expired", finished_at=now, error_code="lease_expired")
        )
        await key.event(db, "step.expired", job.node_id, job.fence)
        if job.fence >= spec.max_attempts:
            await key.fail(db, "lease_exhausted")
            return None
    fence = job.fence + 1
    await db.execute(
        jobs.update()
        .where(key.steps, jobs.c.node_id == job.node_id)
        .values(
            status="claimed", owner=owner, fence=fence, available_at=now + LEASE_MS, error_code=None
        )
    )
    await db.execute(
        attempts.insert().values(
            workspace_id=key.workspace,
            run_id=key.run_id,
            node_id=job.node_id,
            owner=owner,
            fence=fence,
            status="claimed",
            started_at=now,
        )
    )
    if row.status in {"queued", "waiting_approval"}:
        await db.execute(runs.update().where(key.run).values(status="running"))
    await key.event(db, "step.claimed", job.node_id, fence)
    node = next(item for item in spec.nodes if item.id == job.node_id)
    by_id = {item.node_id: item for item in rows}
    inputs = []
    for name in node.depends_on:
        parent = by_id[name]
        if parent.result:
            inputs.append(FixtureResult.model_validate(parent.result))
        elif parent.status == "failed":
            inputs.append(
                FixtureResult(findings=[], model_calls=0, failures={name: parent.error_code})
            )
    spent = sum(item.result["tool_calls"] for item in rows if item.result and item.fence > 0)
    return Claim(key, node, owner, fence, spec, inputs, spec.max_tool_calls - spent, row.actor_id)


async def check_durable_approval(
    db: AsyncConnection, lease: Claim
) -> Literal["waiting", "approved", "denied", "expired"]:
    """Suspend a durable Approval node until decided, or return its settled status."""
    assert isinstance(lease.node, Approval)
    now = await lease.lock(db)
    if now is None:
        return "denied"
    existing = (
        (
            await db.execute(
                select(approvals).where(
                    approvals.c.workspace_id == lease.key.workspace,
                    approvals.c.run_id == lease.key.run_id,
                    approvals.c.node_id == lease.node.id,
                )
            )
        )
        .mappings()
        .one_or_none()
    )
    if existing is None:
        approval_id = uuid4().hex
        await db.execute(
            approvals.insert().values(
                workspace_id=lease.key.workspace,
                id=approval_id,
                run_id=lease.key.run_id,
                node_id=lease.node.id,
                action=lease.node.action or lease.node.id,
                requested_by=lease.actor_id,
                status="pending",
                created_at=now,
                expires_at=now + lease.node.ttl_seconds * 1000,
            )
        )
        await db.execute(
            attempts.update()
            .where(
                lease.key.history,
                attempts.c.node_id == lease.node.id,
                attempts.c.fence == lease.fence,
            )
            .values(status="waiting", finished_at=now)
        )
        await db.execute(
            jobs.update()
            .where(lease.key.steps, jobs.c.node_id == lease.node.id)
            .values(status="waiting_approval", owner=None, available_at=now)
        )
        other_active = await db.scalar(
            select(jobs.c.node_id)
            .where(lease.key.steps, jobs.c.status.in_(("ready", "claimed")))
            .limit(1)
        )
        if other_active is None:
            await db.execute(runs.update().where(lease.key.run).values(status="waiting_approval"))
        await lease.key.event(db, "approval.requested", lease.node.id, lease.fence)
        return "waiting"
    status = str(existing["status"])
    if status == "pending":
        if int(existing["expires_at"]) <= now:
            await db.execute(
                approvals.update()
                .where(
                    approvals.c.workspace_id == lease.key.workspace,
                    approvals.c.id == existing["id"],
                )
                .values(status="expired", decided_at=now, reason="approval_expired")
            )
            await lease.key.event(db, "approval.expired", lease.node.id, lease.fence)
            return "expired"
        await db.execute(
            attempts.update()
            .where(
                lease.key.history,
                attempts.c.node_id == lease.node.id,
                attempts.c.fence == lease.fence,
            )
            .values(status="waiting", finished_at=now)
        )
        await db.execute(
            jobs.update()
            .where(lease.key.steps, jobs.c.node_id == lease.node.id)
            .values(status="waiting_approval", owner=None, available_at=now)
        )
        return "waiting"
    if status == "approved":
        return "approved"
    if status == "expired":
        return "expired"
    return "denied"


async def finish(db: AsyncConnection, lease: Claim, outcome: FixtureResult | StepFailure) -> bool:
    now = await lease.lock(db)
    if now is None:
        return False
    if isinstance(outcome, FixtureResult) and not await broker.ready(db, lease):
        return False
    if isinstance(outcome, StepFailure):
        await broker.interrupt(db, broker.current(lease), now, "attempt_stopped")
    key, name = lease.key, lease.node.id
    error = outcome.code if isinstance(outcome, StepFailure) else None
    retry = (
        isinstance(outcome, StepFailure)
        and outcome.retryable
        and lease.fence < lease.spec.max_attempts
    )
    state: Literal["succeeded", "retry", "failed"] = (
        "retry" if retry else ("failed" if error else "succeeded")
    )
    result = outcome.model_dump(mode="json") if isinstance(outcome, FixtureResult) else None
    # The run lock serializes cancellation, reassignment and successor evaluation.
    started_at = await db.scalar(
        select(attempts.c.started_at).where(
            key.history, attempts.c.node_id == name, attempts.c.fence == lease.fence
        )
    )
    await db.execute(
        attempts.update()
        .where(key.history, attempts.c.node_id == name, attempts.c.fence == lease.fence)
        .values(status=state, finished_at=now, error_code=error)
    )
    from agentos_server.observability import TraceRepository

    await TraceRepository(db, key.workspace).record_span(
        trace_id=key.run_id,
        run_id=key.run_id,
        node_id=name,
        name=f"step:{name}",
        kind="step",
        status="error" if error else "ok",
        started_at=int(started_at) if started_at is not None else now,
        ended_at=now,
        attributes={
            "fence": lease.fence,
            "state": state,
            "node_kind": lease.node.kind,
            **({"error_code": error} if error else {}),
        },
    )
    await db.execute(
        jobs.update()
        .where(key.steps, jobs.c.node_id == name)
        .values(
            status="ready" if retry else state,
            owner=None,
            result=result,
            error_code=error,
            available_at=now + 100 * 2 ** (lease.fence - 1) if retry else now,
        )
    )
    if retry:
        await key.event(db, "step.retry", name, lease.fence)
        return True
    await key.event(db, "step.failed" if error else "step.succeeded", name, lease.fence)
    from agentos_server.recovery import capture_checkpoint

    await capture_checkpoint(db, key, name, lease.fence, state, now)
    children = [n for n in lease.spec.nodes if name in n.depends_on]
    if error and (
        not children or any(not isinstance(n, Join) or n.policy != "collect" for n in children)
    ):
        await key.fail(db, error)
        return True

    return await advance(db, key, lease.spec, now)


async def advance(db: AsyncConnection, key: RunKey, spec: WorkflowSpec, now: int) -> bool:
    """Resolve predicates and terminal state under the owning run transaction."""
    rows = (await db.execute(select(jobs).where(key.steps).order_by(jobs.c.position))).all()
    states = {j.node_id: j.status for j in rows}
    outputs = {j.node_id: FixtureResult.model_validate(j.result) for j in rows if j.result}
    nodes = {n.id: n for n in spec.nodes}
    for job in rows:
        if job.status != "blocked":
            continue
        node = nodes[job.node_id]
        parents = node.depends_on
        if any(states[p] in PENDING for p in parents):
            continue
        missing = any(not f.present for p in parents if p in outputs for f in outputs[p].findings)
        skip = (
            all(states[p] == "skipped" for p in parents)
            or (node.when == "any_missing" and not missing)
            or (node.when == "all_present" and missing)
        )
        states[node.id] = "skipped" if skip else "ready"
        await db.execute(
            jobs.update()
            .where(key.steps, jobs.c.node_id == node.id)
            .values(status=states[node.id], available_at=now)
        )
        if skip:
            await key.event(db, "step.skipped", node.id)
    if any(status in PENDING for status in states.values()):
        return True
    final = outputs.get(spec.output, FixtureResult(findings=[], model_calls=0))
    final.model_calls, final.tool_calls = await usage(db, key)
    await db.execute(
        runs.update()
        .where(key.run)
        .values(status="succeeded", result=final.model_dump(mode="json"))
    )
    await key.event(db, "run.succeeded")
    return True
