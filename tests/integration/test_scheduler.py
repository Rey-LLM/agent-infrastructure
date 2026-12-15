"""Exercise the same transitions on both real database dialects."""

import asyncio
import json
import sys
from dataclasses import replace
from uuid import uuid4

import pytest
import pytest_asyncio
from agentos.runs import RunRequest
from agentos.workflows import WorkflowSpec
from agentos_server.database import (
    enable_sqlite_wal,
    jobs,
    migrate,
    postgres_engine,
    sqlite_engine,
    storage,
    workspaces,
)
from agentos_server.fixture import ChecklistModel, StepFailure, evaluate
from agentos_server.fixture_worker import run_one
from agentos_server.run_repository import RunRepository
from agentos_server.scheduler import RunKey, claim, finish
from agentos_server.workflow import compile_workflow
from agentos_server.workflow_repository import WorkflowRepository
from test_postgres_foundation import postgres_url as postgres_url
from test_workflow_http import EXAMPLE

pytestmark = [pytest.mark.orchestration, pytest.mark.asyncio]


@pytest_asyncio.fixture(
    params=["sqlite", pytest.param("postgres", marks=pytest.mark.requires_services)]
)
async def engine(request, tmp_path):
    if request.param == "sqlite":
        path = tmp_path / "db.sqlite3"
        enable_sqlite_wal(path)
        database = sqlite_engine(path)
    else:
        database = postgres_engine(request.getfixturevalue("postgres_url"))
    async with storage(database):
        await migrate(database)
        yield database


async def submit(engine, spec=None):
    graph = WorkflowSpec.model_validate_json(json.dumps(spec) if spec else EXAMPLE.read_bytes())
    plan = compile_workflow(graph)
    tenant = uuid4().hex
    async with engine.begin() as db:
        await db.execute(workspaces.insert().values(id=tenant, name="Test"))
        await WorkflowRepository(db, tenant).publish(
            "demo", plan, actor_id="owner", request_id=uuid4().hex
        )

    async def start():
        async with engine.begin() as db:
            return await RunRepository(db, tenant).admit(
                RunRequest(workflow_id="demo", revision=plan.revision), "owner", "key"
            )

    pair = await asyncio.gather(start(), start())
    assert pair[0][0].id == pair[1][0].id and pair[0][1] != pair[1][1]
    return RunKey(tenant, pair[0][0].id)


async def complete(engine, lease):
    out = await evaluate(lease.node, lease.inputs, ChecklistModel(), lease.remaining_tools)
    async with engine.begin() as db:
        return await finish(db, lease, out)


async def test_fencing_concurrent_join_and_rollback(engine):
    spec = json.loads(EXAMPLE.read_bytes())
    spec["max_model_calls"] = 3
    key = await submit(engine, spec)
    async with engine.begin() as db:
        old = await claim(db, "a")
        assert await old.renew(db)
        assert await old.reserve(db)
        assert not await old.reserve(db)
        assert not await replace(old, owner="wrong").renew(db)
        await db.execute(
            jobs.update().where(key.steps, jobs.c.node_id == old.node.id).values(available_at=0)
        )
    async with engine.begin() as db:
        assert not await old.renew(db)
        new = await claim(db, "a")
        assert new.fence == 2 and new.node.id == old.node.id
    assert not await complete(engine, old)
    async with engine.begin() as db:
        assert not await old.reserve(db)
    assert not await complete(engine, new)
    async with engine.begin() as db:
        parallel = await claim(db, "b")
        assert parallel.node.id != new.node.id
        assert await new.reserve(db)
        assert await parallel.reserve(db)
    assert sorted(
        await asyncio.gather(
            complete(engine, new), complete(engine, parallel), complete(engine, new)
        )
    ) == [False, True, True]
    async with engine.begin() as db:
        join = await claim(db, "join")
        assert join.node.id == "review"
        assert await claim(db, "other") is None
    out = await evaluate(join.node, join.inputs, ChecklistModel(), 0)
    async with engine.connect() as db:
        tx = await db.begin()
        assert await finish(db, join, out)
        await tx.rollback()
    assert await complete(engine, join)
    async with engine.connect() as db:
        repo = RunRepository(db, key.workspace)
        events = await repo.events(key.run_id)
        assert [e.run_seq for e in events] == list(range(1, len(events) + 1))
        assert [e.type for e in events].count("step.succeeded") == 3
        assert [e.type for e in events].count("run.succeeded") == 1
        assert not await RunKey("neighbor", key.run_id).inspect(db)
        steps = await key.inspect(db)
        assert [a.status for a in steps[0].attempts] == ["expired", "succeeded"]


async def test_cancel_fences_active_attempt_and_deadline(engine):
    key = await submit(engine)
    async with engine.begin() as db:
        lease = await claim(db, "a")
    async with engine.begin() as db:
        assert (await RunRepository(db, key.workspace).cancel(key.run_id)).status == "cancelled"
    assert not await complete(engine, lease)
    async with engine.begin() as db:
        assert not await lease.renew(db)
        assert (await key.inspect(db))[0].attempts[0].status == "cancelled"
    key = await submit(engine)
    async with engine.begin() as db:
        await db.execute(jobs.update().where(key.steps).values(deadline=0))
        assert not await claim(db, "late")
        assert (
            await RunRepository(db, key.workspace).get(key.run_id)
        ).error_code == "deadline_exceeded"


async def test_crash_after_claim_commit(engine):
    key = await submit(engine)
    # Exit abruptly after the first committed node, with the second lease outstanding.
    program = """
import os,sys,asyncio
from pathlib import Path
from agentos_server.database import postgres_engine,sqlite_engine
from agentos_server.fixture import ChecklistModel
from agentos_server.fixture_worker import run_one
from agentos_server.scheduler import claim
async def run():
    engine=(postgres_engine(os.environ["AGENTOS_TEST_POSTGRES_URL"])
            if sys.argv[1]=="postgresql" else sqlite_engine(Path(sys.argv[2])))
    assert await run_one(engine,"child",ChecklistModel())
    async with engine.begin() as db:
        assert (await claim(db,"child")).node.id=="user-checklist"
    os._exit(37)
asyncio.run(run())
"""
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-c", program, engine.dialect.name, str(engine.url.database)
    )
    assert await asyncio.wait_for(child.wait(), 15) == 37
    async with asyncio.timeout(9):
        while True:
            await run_one(engine, "replacement", ChecklistModel())
            async with engine.connect() as db:
                view = await RunRepository(db, key.workspace).get(key.run_id)
            if view.status == "succeeded":
                break
            await asyncio.sleep(0.08)
    async with engine.connect() as db:
        steps = await key.inspect(db)
        assert [[a.status for a in step.attempts] for step in steps] == [
            ["succeeded"],
            ["expired", "succeeded"],
            ["succeeded"],
        ]
        assert view.result.model_calls == 2


@pytest.mark.parametrize("policy", ["collect", "fail_fast"])
async def test_branch_skip_tool_retry_and_join_policy(engine, policy):
    spec = json.loads(EXAMPLE.read_bytes())
    spec["nodes"][0]["tools"] = ["read_notes"]
    spec["max_tool_calls"] = 1
    spec["nodes"][1] = {"kind": "approval", "id": "gate", "depends_on": ["operator-checklist"]}
    spec["nodes"].insert(
        1,
        {
            "kind": "transform",
            "id": "subset",
            "depends_on": ["operator-checklist"],
            "when": "all_present",
            "select": "present",
        },
    )
    spec["nodes"][-1].update(policy=policy, depends_on=["subset", "gate", "operator-checklist"])
    key = await submit(engine, spec)
    async with engine.begin() as db:
        lease = await claim(db, "retry")
        assert await finish(db, lease, StepFailure("busy", retryable=True))
        assert not await claim(db, "early")
        await db.execute(jobs.update().where(key.steps).values(available_at=0))
    while await run_one(engine, "worker", ChecklistModel()):
        pass
    async with engine.connect() as db:
        view = await RunRepository(db, key.workspace).get(key.run_id)
        steps = {step.node_id: step for step in await key.inspect(db)}
        assert steps["subset"].status == "skipped"
        assert steps["gate"].error_code == "approval_unavailable"
        if policy == "collect":
            assert view.result.failures == {"gate": "approval_unavailable"}
            assert view.result.tool_calls == 1
        else:
            assert view.status == "failed" and steps["review"].status == "cancelled"


async def test_retry_respects_dispatch_budget(engine):
    spec = json.loads(EXAMPLE.read_bytes())
    spec.update(nodes=spec["nodes"][:1], output="operator-checklist", max_model_calls=1)
    key = await submit(engine, spec)

    class Disconnected:
        calls = 0

        async def review(self, agent, notes):
            self.calls += 1
            raise StepFailure("disconnect", retryable=True)

    model = Disconnected()
    assert await run_one(engine, "first", model)
    async with engine.begin() as db:
        await db.execute(jobs.update().where(key.steps).values(available_at=0))
    assert await run_one(engine, "second", model)
    async with engine.connect() as db:
        assert (
            await RunRepository(db, key.workspace).get(key.run_id)
        ).error_code == "budget_exhausted"
    assert model.calls == 1
