"""Execute each claim outside SQL transactions with bounded lease renewal."""

import asyncio
from uuid import uuid4

from agentos.memory import MemoryQuery
from agentos.workflows import FixtureAgent
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from agentos_server.diagnostics import emit
from agentos_server.fixture import (
    ChecklistModel,
    ClosedApprovals,
    FixtureModel,
    StepFailure,
    evaluate,
)
from agentos_server.memory import MemoryStore
from agentos_server.scheduler import LEASE_MS, claim, finish


async def run_one(engine: AsyncEngine, owner: str, model: FixtureModel) -> bool:
    async with engine.begin() as db:
        lease = await claim(db, owner)
    if lease is None:
        return False
    async with engine.begin() as db:
        if not await lease.reserve(db):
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
                    output = await evaluate(
                        lease.node,
                        lease.inputs,
                        model,
                        lease.remaining_tools,
                        ClosedApprovals(),
                        memory=context,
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


async def work_fixtures(engine: AsyncEngine, stop: asyncio.Event) -> None:
    owner = uuid4().hex
    model = ChecklistModel()
    while not stop.is_set():
        delay = 0.1
        try:
            if await run_one(engine, owner, model):
                delay = 0
        except* SQLAlchemyError:
            emit("database_unavailable")
            delay = 1
        if delay == 0:
            await asyncio.sleep(0)
            continue
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
