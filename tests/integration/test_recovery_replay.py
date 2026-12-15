"""Phase 8 recovery: durable checkpoints, fork/resume, deterministic offline replay, schedules."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from uuid import uuid4

import pytest
from agentos.recovery import ScheduleCreate
from agentos.runs import RunRequest
from agentos.security import ApprovalDecision
from agentos_server.broker import ToolRegistry
from agentos_server.database import workflow_schedules
from agentos_server.fixture import ChecklistModel
from agentos_server.fixture_worker import run_one
from agentos_server.recovery import (
    CheckpointRepository,
    RecoveryError,
    ScheduleRepository,
    replay_run,
    tick_schedules,
)
from agentos_server.run_repository import RunRejected, RunRepository
from agentos_server.security import ApprovalRepository, ArtifactRepository
from test_local_foundation import cli, get, request, server
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine
from test_scheduler import submit
from test_security_approvals import approval_workflow
from test_workflow_http import EXAMPLE

pytestmark = pytest.mark.recovery_replay


@pytest.mark.asyncio
async def test_checkpoints_fork_offline_replay_and_schedules(engine: object) -> None:
    key = await submit(engine)
    # Execute only the first node, verify checkpoint exists, then complete remaining nodes.
    assert await run_one(engine, "worker", ChecklistModel())
    async with engine.connect() as db:  # type: ignore[attr-defined]
        first_cps = await CheckpointRepository(db, key.workspace).list_for_run(key.run_id)
        assert len(first_cps) == 1
        partial_cp = first_cps[0]
        assert partial_cp.step_states[partial_cp.node_id] == "succeeded"

    while await run_one(engine, "worker", ChecklistModel()):
        pass

    async with engine.connect() as db:  # type: ignore[attr-defined]
        all_cps = await CheckpointRepository(db, key.workspace).list_for_run(key.run_id)
        assert len(all_cps) == 3
        replay = await replay_run(db, key.workspace, key.run_id)
        assert replay.deterministic is True
        assert replay.steps_replayed == 3
        assert len(replay.replayed_findings) == 4
        orig = await RunRepository(db, key.workspace).get(key.run_id)
        assert orig is not None

    # Fork from the first checkpoint: only remaining 2 nodes should need execution!
    async with engine.begin() as db:  # type: ignore[attr-defined]
        forked = await CheckpointRepository(db, key.workspace).fork(
            partial_cp.id, "owner", "fork-key-1"
        )
    executed_steps = 0
    while await run_one(engine, "fork-worker", ChecklistModel()):
        executed_steps += 1
    assert executed_steps == 2

    async with engine.connect() as db:  # type: ignore[attr-defined]
        forked_view = await RunRepository(db, key.workspace).get(forked.id)
        assert forked_view is not None and forked_view.status == "succeeded"
        assert forked_view.result is not None and orig.result is not None
        assert forked_view.result.findings == orig.result.findings

    # Recurring workflow schedule with max_runs=2, pause/resume, and deterministic tick dispatch.
    async with engine.begin() as db:  # type: ignore[attr-defined]
        sched_repo = ScheduleRepository(db, key.workspace)
        sched = await sched_repo.create(
            ScheduleCreate(
                name="nightly-review",
                workflow_id="demo",
                revision=orig.revision,
                interval_seconds=60,
                max_runs=2,
            ),
            "owner",
        )
        assert sched.status == "active" and sched.run_count == 0
        paused = await sched_repo.set_status(sched.id, "paused")
        assert paused.status == "paused"
        # Due paused schedule does not fire.
        await db.execute(
            workflow_schedules.update()
            .where(workflow_schedules.c.id == sched.id)
            .values(next_run_at=0)
        )
        assert await tick_schedules(db) == []
        await sched_repo.set_status(sched.id, "active")
        await db.execute(
            workflow_schedules.update()
            .where(workflow_schedules.c.id == sched.id)
            .values(next_run_at=0)
        )
        first_fired = await tick_schedules(db)
        assert len(first_fired) == 1
        await db.execute(
            workflow_schedules.update()
            .where(workflow_schedules.c.id == sched.id)
            .values(next_run_at=0)
        )
        second_fired = await tick_schedules(db)
        assert len(second_fired) == 1 and second_fired[0] != first_fired[0]
        final_sched = await sched_repo.get(sched.id)
        assert final_sched is not None and final_sched.status == "completed"
        assert final_sched.run_count == 2
        # Clean up scheduled runs so shared PostgreSQL service lane stays isolated.
        for fired_id in (*first_fired, *second_fired):
            await RunRepository(db, key.workspace).cancel(fired_id)


def test_http_checkpoints_replay_fork_and_schedule_loop(tmp_path: Path) -> None:
    profile = tmp_path / "rec"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    token = (profile / "local.token").read_text(encoding="ascii").strip()
    auth = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}

    with server(profile, tmp_path / "server.log") as port:
        assert get(port, "/api/v1/schedules")[0] == 401
        rev = request(
            port,
            "POST",
            "/api/v1/workflows/release-review/revisions",
            auth,
            EXAMPLE.read_bytes(),
        )[2]["revision"]
        status, meta, _ = request(
            port,
            "POST",
            "/api/v1/runs",
            auth | {"Idempotency-Key": uuid4().hex},
            json.dumps({"workflow_id": "release-review", "revision": rev}).encode(),
        )
        assert status == 202
        run_url = meta["location"]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if get(port, run_url, auth)[2]["status"] == "succeeded":
                break
            time.sleep(0.05)

        cps = get(port, f"{run_url}/checkpoints", auth)[2]
        assert len(cps) == 3

        rep_status, _, replay = request(port, "POST", f"{run_url}/replay", auth)
        assert rep_status == 200 and replay["deterministic"] is True

        fork_status, fork_meta, forked = request(
            port,
            "POST",
            f"/api/v1/checkpoints/{cps[0]['id']}/fork",
            auth | {"Idempotency-Key": uuid4().hex},
        )
        assert fork_status == 202
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if get(port, fork_meta["location"], auth)[2]["status"] == "succeeded":
                break
            time.sleep(0.05)
        assert get(port, fork_meta["location"], auth)[2]["status"] == "succeeded"

        # Create a 1-second schedule with max_runs=1 and let the background loop trigger it!
        sched_status, _, sched = request(
            port,
            "POST",
            "/api/v1/schedules",
            auth,
            json.dumps(
                {
                    "name": "fast-check",
                    "workflow_id": "release-review",
                    "revision": rev,
                    "interval_seconds": 1,
                    "max_runs": 1,
                }
            ).encode(),
        )
        assert sched_status == 201
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            current = get(port, f"/api/v1/schedules/{sched['id']}", auth)[2]
            if current["status"] == "completed":
                break
            time.sleep(0.1)
        assert current["status"] == "completed" and current["last_run_id"] is not None


@pytest.mark.asyncio
async def test_final_fork_settles_without_dispatch_and_preserves_idempotency(engine):
    key = await submit(engine)
    async with engine.connect() as db:
        with pytest.raises(RecoveryError, match="terminal"):
            await replay_run(db, key.workspace, key.run_id)
    while await run_one(engine, "source", ChecklistModel()):
        pass
    async with engine.begin() as db:
        repo = CheckpointRepository(db, key.workspace)
        checkpoints = await repo.list_for_run(key.run_id)
        final = next(cp for cp in checkpoints if cp.node_id == "review")
        child = await repo.fork(final.id, "owner", "fork")
        assert child.status == "succeeded" and child.result.model_calls == 0
        assert await repo.fork(final.id, "owner", "fork") == child
        assert (await replay_run(db, key.workspace, child.id)).comparison == "match"
        with pytest.raises(RunRejected, match="idempotency_conflict"):
            await repo.fork(checkpoints[0].id, "owner", "fork")
        with pytest.raises(RunRejected, match="idempotency_conflict"):
            await RunRepository(db, key.workspace).admit(
                RunRequest(workflow_id=child.workflow_id, revision=child.revision), "owner", "fork"
            )
        with pytest.raises(RunRejected, match="idempotency_conflict"):
            await repo.fork(final.id, "owner", "key")
        assert await CheckpointRepository(db, "neighbor").get(final.id) is None
    assert not await run_one(engine, "extra", ChecklistModel())


@pytest.mark.asyncio
async def test_fork_reopens_approval_before_write(engine):
    key = await submit(engine, approval_workflow())
    registry = ToolRegistry(enable_artifacts=True)

    async def drain():
        while await run_one(engine, "worker", ChecklistModel(), registry):
            pass

    await drain()
    async with engine.begin() as db:
        approvals = ApprovalRepository(db, key.workspace)
        (pending,) = await approvals.list("pending")
        await approvals.decide(pending.id, "owner", ApprovalDecision(decision="approve"))
    await drain()
    async with engine.begin() as db:
        repo = CheckpointRepository(db, key.workspace)
        checkpoints = await repo.list_for_run(key.run_id)
        published = next(cp for cp in checkpoints if cp.node_id == "publisher")
        child = await repo.fork(published.id, "owner", "new-operation")
    await drain()
    async with engine.begin() as db:
        assert not await ArtifactRepository(db, key.workspace).list(child.id)
        approvals = ApprovalRepository(db, key.workspace)
        (second,) = await approvals.list("pending")
        assert second.run_id == child.id and second.id != pending.id
        await approvals.decide(second.id, "owner", ApprovalDecision(decision="deny"))
    await drain()
    async with engine.connect() as db:
        assert len(await ArtifactRepository(db, key.workspace).list()) == 1
        assert (await RunRepository(db, key.workspace).get(child.id)).status == "failed"


@pytest.mark.asyncio
async def test_fork_rechecks_predicates_and_replay_flags_missing_memory(engine):
    graph = {
        "schema_version": 1,
        "output": "branch",
        "max_model_calls": 1,
        "nodes": [
            {
                "kind": "fixture_agent",
                "id": "a",
                "required_terms": ["missing"],
                "memory_query": "notes",
            },
            {
                "kind": "transform",
                "id": "branch",
                "depends_on": ["a"],
                "select": "missing",
                "when": "all_present",
            },
        ],
    }
    key = await submit(engine, graph)
    assert await run_one(engine, "source", ChecklistModel())
    async with engine.begin() as db:
        repo = CheckpointRepository(db, key.workspace)
        (first,) = await repo.list_for_run(key.run_id)
        child = await repo.fork(first.id, "owner", "fresh")
        assert child.status == "succeeded" and child.result.findings == []
        events = await RunRepository(db, key.workspace).events(child.id)
        assert [event.type for event in events] == ["run.queued", "step.skipped", "run.succeeded"]
        result = await replay_run(db, key.workspace, key.run_id)
        assert not result.deterministic and result.comparison == "incomplete"
        assert result.steps_replayed == 0
        assert [d.reason for d in result.diffs] == ["uncaptured_memory", "uncaptured_dependency"]


@pytest.mark.asyncio
async def test_saturated_schedule_defers_without_consuming_a_run(engine, monkeypatch):
    key = await submit(engine)
    monkeypatch.setattr("agentos_server.run_repository.QUEUE_LIMIT", 1)
    async with engine.begin() as db:
        schedules = ScheduleRepository(db, key.workspace)
        runs = RunRepository(db, key.workspace)
        original = await runs.get(key.run_id)
        schedule = await schedules.create(
            ScheduleCreate(
                name="retry",
                workflow_id="demo",
                revision=original.revision,
                interval_seconds=60,
                max_runs=1,
            ),
            "owner",
        )
        due = workflow_schedules.update().where(workflow_schedules.c.id == schedule.id)
        await db.execute(due.values(next_run_at=0))
        assert await tick_schedules(db) == []
        deferred = await schedules.get(schedule.id)
        assert deferred.status == "active" and deferred.run_count == 0
        assert deferred.next_run_at > 0 and deferred.last_run_id is None
        await runs.cancel(key.run_id)
        await db.execute(due.values(next_run_at=0))
        (fired,) = await tick_schedules(db)
        assert (await schedules.get(schedule.id)).status == "completed"
        await runs.cancel(fired)


@pytest.mark.asyncio
async def test_automatic_and_manual_triggers_share_last_slot(engine):
    key = await submit(engine)
    async with engine.begin() as db:
        repo = RunRepository(db, key.workspace)
        original = await repo.get(key.run_id)
        await repo.cancel(key.run_id)
        schedule = await ScheduleRepository(db, key.workspace).create(
            ScheduleCreate(
                name="once",
                workflow_id="demo",
                revision=original.revision,
                interval_seconds=60,
                max_runs=1,
            ),
            "owner",
        )
        await db.execute(
            workflow_schedules.update()
            .where(workflow_schedules.c.id == schedule.id)
            .values(next_run_at=0)
        )

    async def manual(actor):
        try:
            async with engine.begin() as db:
                view = await ScheduleRepository(db, key.workspace).trigger_now(schedule.id, actor)
                return [view.id]
        except RecoveryError as exc:
            assert exc.code == "schedule_terminal"
            return []

    async def automatic():
        async with engine.begin() as db:
            return await tick_schedules(db)

    results = await asyncio.gather(manual("one"), automatic(), manual("two"))
    (winner,) = [run for group in results for run in group]
    async with engine.begin() as db:
        final = await ScheduleRepository(db, key.workspace).get(schedule.id)
        assert final.last_run_id == winner and final.status == "completed" and final.run_count == 1
        await RunRepository(db, key.workspace).cancel(winner)
