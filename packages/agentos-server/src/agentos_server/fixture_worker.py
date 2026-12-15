"""Execute each claim outside SQL transactions with bounded lease renewal."""

import asyncio
from uuid import uuid4

from agentos.memory import MemoryQuery
from agentos.workflows import Approval, FixtureAgent
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from agentos_server.broker import ToolBroker, ToolRegistry
from agentos_server.diagnostics import emit
from agentos_server.fixture import (
    ApprovalPolicy,
    ChecklistModel,
    ClosedApprovals,
    FixtureModel,
    StepFailure,
    evaluate,
)
from agentos_server.memory import MemoryStore
from agentos_server.scheduler import LEASE_MS, check_durable_approval, claim, finish


class DurableApproved:
    def authorized(self, node: Approval) -> bool:
        return True


async def run_one(
    engine: AsyncEngine, owner: str, model: FixtureModel, registry: ToolRegistry | None = None
) -> bool:
    async with engine.begin() as db:
        lease = await claim(db, owner)
    if lease is None:
        return False
    async with engine.begin() as db:
        if not await lease.reserve(db):
            return True
        approval_policy: ApprovalPolicy = ClosedApprovals()
        if isinstance(lease.node, Approval) and lease.node.mode == "durable":
            decision = await check_durable_approval(db, lease)
            if decision == "waiting":
                return True
            if decision == "approved":
                approval_policy = DurableApproved()
            elif decision == "expired":
                await finish(db, lease, StepFailure("approval_expired"))
                return True
            else:
                await finish(db, lease, StepFailure("approval_denied"))
                return True
        context: tuple[str, ...] = ()
        if isinstance(lease.node, FixtureAgent) and lease.node.memory_query:
            store = MemoryStore(db, lease.key.workspace, lease.actor_id)
            items = await store.lexical(MemoryQuery(query=lease.node.memory_query, limit=3))
            context = tuple(item.content for item in items)
    async with asyncio.TaskGroup() as group:

        async def execute() -> None:
            try:
                async with asyncio.timeout(10):
                    result = None
                    if isinstance(lease.node, FixtureAgent) and lease.node.tools:
                        broker = ToolBroker(engine, registry or ToolRegistry())
                        result = await broker.invoke(lease)
                    output = await evaluate(
                        lease.node,
                        lease.inputs,
                        model,
                        lease.remaining_tools,
                        approval_policy,
                        memory=context,
                        tool_output=result,
                    )
            except TimeoutError:
                failure = StepFailure("step_timeout", retryable=True)
            except StepFailure as exc:
                failure = exc
            else:
                async with engine.begin() as db:
                    await finish(db, lease, output)
                return
            async with engine.begin() as db:
                await finish(db, lease, failure)

        task = group.create_task(execute())
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=LEASE_MS / 3000)
            if done:
                break
            async with engine.begin() as db:
                if not await lease.renew(db):
                    task.cancel()
                    break
    return True


async def work_fixtures(
    engine: AsyncEngine, stop: asyncio.Event, registry: ToolRegistry, wake: asyncio.Event
) -> None:
    owner = uuid4().hex
    model = ChecklistModel()
    while not stop.is_set():
        # Clear before scanning so a concurrent commit during the scan is not lost.
        wake.clear()
        signal = wake
        delay = 0.1
        try:
            if await run_one(engine, owner, model, registry):
                delay = 0
        except* SQLAlchemyError:
            emit("database_unavailable")
            signal = stop
            delay = 1
        if delay == 0:
            await asyncio.sleep(0)
            continue
        try:
            # Polling still finds remote commits, due retries and expired leases.
            await asyncio.wait_for(signal.wait(), timeout=delay)
        except TimeoutError:
            pass
