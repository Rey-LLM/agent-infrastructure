"""Native operation lifecycle through worker transactions and authenticated HTTP."""

import asyncio
import json
import time
from dataclasses import replace
from uuid import uuid4

import pytest
from agentos.runs import FixtureResult
from agentos.tools import ToolOutput
from agentos_server.broker import ToolBroker, ToolRegistry, inspect_tools
from agentos_server.database import fixture_markers, jobs
from agentos_server.fixture import ChecklistModel, StepFailure
from agentos_server.fixture_worker import run_one
from agentos_server.run_repository import RunRepository
from agentos_server.scheduler import RunKey, claim, finish
from sqlalchemy import select
from test_local_foundation import cli, get, request, server
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine
from test_scheduler import submit

pytestmark = pytest.mark.mcp_tools


def spec(**fields):
    return {
        "schema_version": 1,
        "output": "review",
        "max_model_calls": 3,
        "max_tool_calls": 3,
        "nodes": [
            {
                "kind": "fixture_agent",
                "id": "review",
                "required_terms": ["migration"],
                "tools": ["mark_review"],
                **fields,
            }
        ],
    }


async def markers(db, key):
    return list(
        await db.scalars(
            select(fixture_markers.c.operation_id).where(
                fixture_markers.c.workspace_id == key.workspace,
                fixture_markers.c.run_id == key.run_id,
            )
        )
    )


@pytest.mark.asyncio
async def test_duplicate_dispatch_and_crash_after_receipt(engine):
    key = await submit(engine, spec())
    registry = ToolRegistry()
    broker = ToolBroker(engine, registry)
    async with engine.begin() as db:
        lease = await claim(db, "first")
        assert await lease.reserve(db)
        assert not await finish(db, lease, FixtureResult(findings=[], model_calls=1))
        (held,) = await inspect_tools(db, key)
        assert held.state == "held"
        assert not await inspect_tools(db, RunKey("neighbor", key.run_id))
    with pytest.raises(StepFailure):
        await broker.invoke(replace(lease, actor_id="other"))
    results = await asyncio.gather(
        broker.invoke(lease), broker.invoke(lease), return_exceptions=True
    )
    assert sum(isinstance(item, ToolOutput) for item in results) == 1
    assert sum(isinstance(item, StepFailure) for item in results) == 1
    async with engine.begin() as db:
        assert await markers(db, key) == [held.operation_id]
        # Lose the worker after receipt commit and before step completion.
        await db.execute(jobs.update().where(key.steps).values(available_at=0))
    assert await run_one(engine, "second", ChecklistModel())
    async with engine.connect() as db:
        first, second = await inspect_tools(db, key)
        assert [first.fence, second.fence] == [1, 2]
        assert first.state == second.state == "succeeded"
        assert first.operation_id == second.operation_id == held.operation_id
        assert await markers(db, key) == [held.operation_id]
        view = await RunRepository(db, key.workspace).get(key.run_id)
        assert view.status == "succeeded" and view.result.tool_calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["cancel", "expire", "revoke"])
async def test_interruption_while_dispatched(engine, stop):
    key = await submit(engine, spec())
    entered = asyncio.Event()
    release = asyncio.Event()

    async def wait_for_release(args, operation_id):
        entered.set()
        await release.wait()
        return ToolOutput(notes="not persisted")

    registry = ToolRegistry()
    registry.handlers["mark_review"] = wait_for_release
    async with engine.begin() as db:
        lease = await claim(db, "first")
        assert await lease.reserve(db)
    started = asyncio.create_task(ToolBroker(engine, registry).invoke(lease))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        async with engine.begin() as db:
            (op,) = await inspect_tools(db, key)
            assert op.state == "dispatched" and not await markers(db, key)
            if stop == "cancel":
                await RunRepository(db, key.workspace).cancel(key.run_id)
            elif stop == "expire":
                await db.execute(jobs.update().where(key.steps).values(available_at=0))
            else:
                registry.enabled = False
    finally:
        release.set()
    with pytest.raises(StepFailure) as denied:
        await started
    async with engine.begin() as db:
        assert not await markers(db, key)
        assert await finish(db, lease, denied.value) == (stop == "revoke")
    if stop == "expire":
        assert await run_one(engine, "other", ChecklistModel())
    async with engine.connect() as db:
        history = await inspect_tools(db, key)
        assert history[0].state == ("failed" if stop == "revoke" else "unknown")
        assert "not persisted" not in history[0].model_dump_json()
        assert len(await markers(db, key)) == int(stop == "expire")


@pytest.mark.asyncio
@pytest.mark.parametrize("denied", ["disabled", "schema", "invalid", "disconnect"])
async def test_broker_failures(engine, denied):
    fields = {"tool_revision": "0" * 64} if denied == "schema" else {}
    key = await submit(engine, spec(**fields))
    invoked = []
    registry = ToolRegistry(enabled=denied != "disabled")

    async def adapter(args, identifier):
        invoked.append(identifier)
        if denied == "disconnect":
            raise ConnectionError("private")
        return ToolOutput.model_construct(notes="x" * 5000)

    registry.handlers["mark_review"] = adapter
    assert await run_one(engine, "first", ChecklistModel(), registry)
    async with engine.begin() as db:
        (op,) = await inspect_tools(db, key)
        assert not await markers(db, key)
        if denied in ("disabled", "schema"):
            assert not invoked and op.state == "rejected" and op.dispatched_at is None
        else:
            assert invoked == [op.operation_id] and op.state == "failed"
            assert "private" not in op.model_dump_json()
        if denied == "disconnect":
            await db.execute(jobs.update().where(key.steps).values(available_at=0))
    if denied == "disconnect":
        assert await run_one(engine, "retry", ChecklistModel())
        async with engine.connect() as db:
            assert await markers(db, key) == invoked


def test_catalog_and_scoped_receipts(tmp_path):
    profile = tmp_path / "local"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    token = (profile / "local.token").read_text().strip()
    auth = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
    for disabled in [False, True]:
        args = ["--disable-fixture-tools"] if disabled else []
        with server(profile, tmp_path / "log", *args) as port:
            path = "/api/v1/tools"
            assert get(port, path)[0] == 401
            tools = {v["name"]: v for v in get(port, path, auth)[2]}
            assert set(tools) == {"read_notes", "mark_review"}
            assert tools["read_notes"]["enabled"] != disabled
            graph = spec(tools=["read_notes"], tool_revision=tools["read_notes"]["digest"])
            rev = request(
                port, "POST", "/api/v1/workflows/notes/revisions", auth, json.dumps(graph).encode()
            )[2]["revision"]
            payload = json.dumps({"workflow_id": "notes", "revision": rev}).encode()
            status, meta, _ = request(
                port, "POST", "/api/v1/runs", auth | {"Idempotency-Key": uuid4().hex}, payload
            )
            assert status == 202
            url = meta["location"] + "/tools"
            assert get(port, url)[0] == 401
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                ops = get(port, url, auth)[2]
                if ops and ops[0]["finished_at"]:
                    break
                time.sleep(0.04)
            assert len(ops) == 1
            assert ops[0]["state"] == ("rejected" if disabled else "succeeded")
            assert bool(ops[0]["output_digest"]) != disabled
