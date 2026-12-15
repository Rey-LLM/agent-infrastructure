"""Phase 6 security: durable approvals, workspace artifacts, policy gating, and sandbox."""

from __future__ import annotations

import json
import time
from pathlib import Path
from uuid import uuid4

import pytest
from agentos.security import ApprovalDecision, SandboxStatus
from agentos.workflows import WorkflowSpec
from agentos_server.broker import ToolRegistry, inspect_tools
from agentos_server.database import approvals, jobs
from agentos_server.fixture import ChecklistModel
from agentos_server.fixture_worker import run_one
from agentos_server.run_repository import RunRepository
from agentos_server.sandbox import (
    PolicyEnforcedSandbox,
    SandboxPolicy,
    SandboxPolicyError,
    SandboxRequest,
    SandboxResult,
    SandboxUnavailableError,
)
from agentos_server.security import (
    ApprovalError,
    ApprovalRepository,
    ArtifactRepository,
    PolicyEngine,
)
from agentos_server.workflow import InvalidWorkflow, compile_workflow
from test_local_foundation import cli, get, request, server
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine
from test_scheduler import submit

pytestmark = pytest.mark.security_approval


def approval_workflow(*, ttl_seconds: int = 3600, with_publish: bool = True) -> dict[str, object]:
    nodes: list[dict[str, object]] = [
        {
            "kind": "fixture_agent",
            "id": "operator-checklist",
            "required_terms": ["migration", "rollback"],
        },
        {
            "kind": "fixture_agent",
            "id": "user-checklist",
            "required_terms": ["compatibility", "known issues"],
        },
        {
            "kind": "join",
            "id": "review",
            "depends_on": ["operator-checklist", "user-checklist"],
        },
        {
            "kind": "approval",
            "id": "publish-gate",
            "depends_on": ["review"],
            "mode": "durable",
            "action": "publish_report",
            "ttl_seconds": ttl_seconds,
        },
    ]
    output = "publish-gate"
    max_model_calls = 2
    max_tool_calls = 0
    if with_publish:
        nodes.append(
            {
                "kind": "fixture_agent",
                "id": "publisher",
                "depends_on": ["publish-gate"],
                "tools": ["publish_report"],
                "required_terms": ["migration"],
            }
        )
        output = "publisher"
        max_model_calls = 3
        max_tool_calls = 1
    return {
        "schema_version": 1,
        "nodes": nodes,
        "output": output,
        "max_model_calls": max_model_calls,
        "max_tool_calls": max_tool_calls,
    }


def test_publish_report_requires_durable_approval_ancestor() -> None:
    unapproved = {
        "schema_version": 1,
        "nodes": [
            {
                "kind": "fixture_agent",
                "id": "publisher",
                "tools": ["publish_report"],
                "required_terms": ["migration"],
            }
        ],
        "output": "publisher",
        "max_model_calls": 1,
        "max_tool_calls": 1,
    }
    spec = WorkflowSpec.model_validate_json(json.dumps(unapproved))
    with pytest.raises(InvalidWorkflow, match="durable approval ancestor"):
        compile_workflow(spec)


@pytest.mark.asyncio
async def test_durable_approval_approve_and_publish_artifact(engine: object) -> None:
    registry = ToolRegistry(enable_artifacts=True)
    key = await submit(engine, approval_workflow())

    # Run until the durable approval pauses the workflow.
    for _ in range(10):
        if not await run_one(engine, "worker", ChecklistModel(), registry):
            break

    async with engine.connect() as db:  # type: ignore[attr-defined]
        view = await RunRepository(db, key.workspace).get(key.run_id)
        assert view is not None and view.status == "waiting_approval"
        pending = await ApprovalRepository(db, key.workspace).list(status="pending")
        assert len(pending) == 1
        req = pending[0]
        assert req.run_id == key.run_id and req.action == "publish_report"
        assert await ArtifactRepository(db, key.workspace).list(run_id=key.run_id) == []

    # Approve durably.
    async with engine.begin() as db:  # type: ignore[attr-defined]
        decided = await ApprovalRepository(db, key.workspace).decide(
            req.id, "owner", ApprovalDecision(decision="approve", reason="looks good")
        )
        assert decided.status == "approved" and decided.decided_by == "owner"
        with pytest.raises(ApprovalError, match="already decided"):
            await ApprovalRepository(db, key.workspace).decide(
                req.id, "owner", ApprovalDecision(decision="deny")
            )

    # Complete remaining steps.
    for _ in range(10):
        if not await run_one(engine, "worker", ChecklistModel(), registry):
            break

    async with engine.connect() as db:  # type: ignore[attr-defined]
        view = await RunRepository(db, key.workspace).get(key.run_id)
        assert view is not None and view.status == "succeeded"
        artifacts = await ArtifactRepository(db, key.workspace).list(run_id=key.run_id)
        assert len(artifacts) == 1
        full = await ArtifactRepository(db, key.workspace).get(artifacts[0].id)
        assert full is not None and full.content is not None
        report = json.loads(full.content)
        assert report["run_id"] == key.run_id
        assert len(report["findings"]) == 4
        (op,) = await inspect_tools(db, key)
        assert op.tool == "publish_report" and op.state == "succeeded"


@pytest.mark.asyncio
async def test_durable_approval_denial_and_expiration(engine: object) -> None:
    registry = ToolRegistry(enable_artifacts=True)

    # 1. Explicit denial prevents artifact publication and fails run.
    deny_key = await submit(engine, approval_workflow())
    for _ in range(10):
        if not await run_one(engine, "worker", ChecklistModel(), registry):
            break
    async with engine.begin() as db:  # type: ignore[attr-defined]
        (req,) = await ApprovalRepository(db, deny_key.workspace).list(status="pending")
        await ApprovalRepository(db, deny_key.workspace).decide(
            req.id, "owner", ApprovalDecision(decision="deny", reason="missing rollback plan")
        )
    for _ in range(10):
        if not await run_one(engine, "worker", ChecklistModel(), registry):
            break
    async with engine.connect() as db:  # type: ignore[attr-defined]
        view = await RunRepository(db, deny_key.workspace).get(deny_key.run_id)
        assert view is not None and view.status == "failed"
        assert view.error_code == "approval_denied"
        assert await ArtifactRepository(db, deny_key.workspace).list(run_id=deny_key.run_id) == []

    # 2. Expired approval fails automatically on next worker tick.
    exp_key = await submit(engine, approval_workflow())
    for _ in range(10):
        if not await run_one(engine, "worker", ChecklistModel(), registry):
            break
    async with engine.begin() as db:  # type: ignore[attr-defined]
        await db.execute(
            approvals.update()
            .where(approvals.c.workspace_id == exp_key.workspace)
            .values(expires_at=0)
        )
        await db.execute(jobs.update().where(exp_key.steps).values(available_at=0))
    for _ in range(10):
        if not await run_one(engine, "worker", ChecklistModel(), registry):
            break
    async with engine.connect() as db:  # type: ignore[attr-defined]
        view = await RunRepository(db, exp_key.workspace).get(exp_key.run_id)
        assert view is not None and view.status == "failed"
        assert view.error_code == "approval_expired"


def test_http_approval_restart_and_artifact_inspection(tmp_path: Path) -> None:
    profile = tmp_path / "local"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    token = (profile / "local.token").read_text(encoding="ascii").strip()
    auth = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}

    # First launch: publish workflow, submit run, wait for waiting_approval, then restart!
    with server(profile, tmp_path / "first.log", "--enable-artifacts") as port:
        assert get(port, "/api/v1/approvals")[0] == 401
        sandbox = get(port, "/api/v1/sandbox/status", auth)[2]
        assert sandbox["available"] is False

        rev = request(
            port,
            "POST",
            "/api/v1/workflows/release-publish/revisions",
            auth,
            json.dumps(approval_workflow()).encode(),
        )[2]["revision"]
        status, meta, _ = request(
            port,
            "POST",
            "/api/v1/runs",
            auth | {"Idempotency-Key": uuid4().hex},
            json.dumps({"workflow_id": "release-publish", "revision": rev}).encode(),
        )
        assert status == 202
        run_url = meta["location"]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if get(port, run_url, auth)[2]["status"] == "waiting_approval":
                break
            time.sleep(0.05)
        assert get(port, run_url, auth)[2]["status"] == "waiting_approval"
        pending = get(port, "/api/v1/approvals?status=pending", auth)[2]
        assert len(pending) == 1
        approval_id = pending[0]["id"]

    # Second launch after restart: approval persists; approve and inspect published artifact!
    with server(profile, tmp_path / "second.log", "--enable-artifacts") as port:
        fetched = get(port, f"/api/v1/approvals/{approval_id}", auth)[2]
        assert fetched["status"] == "pending"
        dec_status, _, decided = request(
            port,
            "POST",
            f"/api/v1/approvals/{approval_id}/decision",
            auth,
            json.dumps({"decision": "approve", "reason": "verified after restart"}).encode(),
        )
        assert dec_status == 200 and decided["status"] == "approved"

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            run_view = get(port, run_url, auth)[2]
            if run_view["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.05)
        assert run_view["status"] == "succeeded"

        artifacts = get(port, f"/api/v1/artifacts?run_id={run_view['id']}", auth)[2]
        assert len(artifacts) == 1
        detail = get(port, f"/api/v1/artifacts/{artifacts[0]['id']}", auth)[2]
        assert detail["content_type"] == "application/json"
        assert len(json.loads(detail["content"])["findings"]) == 4


@pytest.mark.asyncio
async def test_policy_engine_and_fail_closed_sandbox() -> None:
    assert PolicyEngine.evaluate("read").allowed
    assert not PolicyEngine.evaluate("workspace_artifact", approved=False).allowed
    assert PolicyEngine.evaluate("workspace_artifact", approved=True).allowed
    assert not PolicyEngine.evaluate("sandbox_exec", approved=True, sandbox_ready=False).allowed

    # Default sandbox fails closed without spawning anything.
    default_sandbox = PolicyEnforcedSandbox()
    assert not default_sandbox.status().available
    with pytest.raises(SandboxUnavailableError):
        await default_sandbox.execute(SandboxRequest(command="/usr/bin/python3", args=("-V",)))

    # Policy violations fail before invoking even a mock available backend.
    class MockBackend:
        calls = 0

        def status(self) -> SandboxStatus:
            return SandboxStatus(backend="mock", available=True, reason="ready")

        async def run(self, req: SandboxRequest, policy: SandboxPolicy) -> SandboxResult:
            self.calls += 1
            return SandboxResult(exit_code=0, stdout="ok", stderr="")

    backend = MockBackend()
    sandbox = PolicyEnforcedSandbox(
        policy=SandboxPolicy(timeout_seconds=5, allow_network=False), backend=backend
    )
    with pytest.raises(SandboxPolicyError, match="Network egress"):
        await sandbox.execute(SandboxRequest(command="/usr/bin/python3", network=True))
    with pytest.raises(SandboxPolicyError, match="allowlist"):
        await sandbox.execute(SandboxRequest(command="/bin/sh"))
    with pytest.raises(SandboxPolicyError, match="timeout"):
        await sandbox.execute(SandboxRequest(command="/usr/bin/python3", timeout_seconds=20))
    assert backend.calls == 0

    result = await sandbox.execute(SandboxRequest(command="/usr/bin/python3", args=("-c", "1+1")))
    assert result.exit_code == 0 and backend.calls == 1
