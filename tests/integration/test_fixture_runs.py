import asyncio
import json
import time
from pathlib import Path
from uuid import uuid4

import pytest
from agentos.runs import RunRequest
from agentos.workflows import WorkflowSpec
from agentos_server.database import sqlite_engine, storage
from agentos_server.run_repository import RunRepository
from agentos_server.scheduler import claim
from agentos_server.workflow import compile_workflow
from agentos_server.workflow_repository import WorkflowRepository
from test_local_foundation import cli, get, request, server
from test_workflow_http import EXAMPLE

pytestmark = pytest.mark.orchestration


def test_offline_demo_and_run_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    guard = tmp_path / "guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        "import sys\n"
        "def loopback_only(event, arguments):\n"
        "    if event == 'socket.connect' and arguments[1][0] != '127.0.0.1':\n"
        "        raise RuntimeError('Unexpected network destination')\n"
        "sys.addaudithook(loopback_only)\n"
        "print('Fixture network guard active', file=sys.stderr)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(guard))
    profile = tmp_path / "profile"
    init = cli("init", "--profile", "local", "--data-dir", str(profile))
    assert init.returncode == 0, init.stderr
    results = [
        cli("demo", "--profile", "local", "--data-dir", str(profile), "--json") for _ in range(2)
    ]
    for process in results:
        assert process.returncode == 0, process.stderr
        assert "Fixture network guard active" in process.stderr
    first, second = (json.loads(process.stdout) for process in results)
    assert first["run"]["id"] != second["run"]["id"]
    assert first["run"]["result"] == second["run"]["result"]
    assert first["run"]["result"] == {
        "model_calls": 2,
        "tool_calls": 0,
        "failures": {},
        "cost_usd": "0",
        "findings": [
            {"agent_id": "operator-checklist", "term": "migration", "present": True},
            {"agent_id": "operator-checklist", "term": "rollback", "present": False},
            {"agent_id": "user-checklist", "term": "compatibility", "present": True},
            {"agent_id": "user-checklist", "term": "known issues", "present": False},
        ],
    }
    assert [event["type"] for event in first["events"]] == [
        "run.queued",
        *(["step.claimed", "step.succeeded"] * 3),
        "run.succeeded",
    ]
    assert [event["run_seq"] for event in first["events"]] == list(range(1, 9))

    token = (profile / "local.token").read_text(encoding="ascii").strip()
    auth = {"Authorization": f"Bearer {token}"}
    with server(profile, tmp_path / "restart.log") as port:
        run_id = first["run"]["id"]
        path = f"/api/v1/runs/{run_id}"
        assert get(port, path)[0] == 401
        assert get(port, path, auth)[2] == first["run"]
        steps = get(port, path + "/steps", auth)[2]
        assert len(steps) == 3 and all(
            step["attempts"][0]["status"] == "succeeded" for step in steps
        )
        assert get(port, f"{path}/events", auth)[2] == first["events"]
        assert request(port, "POST", f"{path}/cancel", auth)[0] == 409

        submission = {"workflow_id": "release-review", "revision": first["run"]["revision"]}
        content = auth | {"Content-Type": "application/json", "Idempotency-Key": uuid4().hex}
        payload = json.dumps(submission).encode()
        opened, headers, queued = request(port, "POST", "/api/v1/runs", content, payload)
        assert opened == 202 and headers["location"] == f"/api/v1/runs/{queued['id']}"
        repeated, _, replayed = request(port, "POST", "/api/v1/runs", content, payload)
        assert repeated == 200 and replayed["id"] == queued["id"]
        changed = json.dumps(submission | {"workflow_id": "other"}).encode()
        assert request(port, "POST", "/api/v1/runs", content, changed)[0] == 409


def test_worker_retries_rolled_back_fixture_and_skips_cancelled_run(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    init = cli("init", "--data-dir", str(profile))
    assert init.returncode == 0, init.stderr
    plan = compile_workflow(WorkflowSpec.model_validate_json(EXAMPLE.read_bytes()))
    submission = RunRequest(workflow_id="notes", revision=plan.revision)

    async def seed_queue() -> tuple[str, str]:
        async with storage(sqlite_engine(profile / "agentos.sqlite3")) as engine:
            async with engine.begin() as connection:
                await WorkflowRepository(connection, "local").publish(
                    "notes", plan, actor_id="local-owner", request_id=uuid4().hex
                )
                queue = RunRepository(connection, "local")
                queued, _ = await queue.admit(submission, "local-owner", "retry")
                cancelled, _ = await queue.admit(submission, "local-owner", "cancel")
                await queue.cancel(cancelled.id)
            async with engine.connect() as connection:
                transaction = await connection.begin()
                assert await claim(connection, "rollback")
                await transaction.rollback()
        return queued.id, cancelled.id

    queued_id, cancelled_id = asyncio.run(seed_queue())
    token = (profile / "local.token").read_text(encoding="ascii").strip()
    auth = {"Authorization": f"Bearer {token}"}
    with server(profile, tmp_path / "resume.log") as port:
        path = f"/api/v1/runs/{queued_id}"
        until = time.monotonic() + 5
        while time.monotonic() < until and get(port, path, auth)[2]["status"] in {
            "queued",
            "running",
        }:
            time.sleep(0.03)
        assert get(port, path, auth)[2]["status"] == "succeeded"
        events = get(port, f"{path}/events", auth)[2]
        assert [event["type"] for event in events] == [
            "run.queued",
            *(["step.claimed", "step.succeeded"] * 3),
            "run.succeeded",
        ]
        stopped = f"/api/v1/runs/{cancelled_id}"
        assert get(port, stopped, auth)[2]["status"] == "cancelled"
        assert request(port, "POST", f"{stopped}/cancel", auth)[2]["status"] == "cancelled"
        assert [event["type"] for event in get(port, f"{stopped}/events", auth)[2]] == [
            "run.queued",
            "run.cancelled",
        ]
