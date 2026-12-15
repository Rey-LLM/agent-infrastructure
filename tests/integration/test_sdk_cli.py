"""Phase 9 SDK & CLI: typed sync/async client, dependency isolation, and CLI subcommands."""

from __future__ import annotations

import json
from importlib.metadata import requires
from pathlib import Path

import pytest
from agentos import AgentOSClient, AgentOSError, AsyncAgentOSClient
from agentos.memory import MemoryQuery, MemoryWrite, StatePatch
from agentos.observability import EvalSuiteRequest
from agentos.recovery import ScheduleCreate
from test_local_foundation import cli, server
from test_security_approvals import approval_workflow
from test_workflow_http import EXAMPLE

pytestmark = pytest.mark.sdk_cli


def test_client_package_has_no_server_or_db_dependencies() -> None:
    reqs = [r.lower() for r in (requires("agentos-client") or ())]
    assert len(reqs) == 1 and reqs[0].startswith("pydantic")
    for forbidden in ("fastapi", "sqlalchemy", "uvicorn", "mcp", "aiosqlite", "asyncpg"):
        assert all(forbidden not in r for r in reqs)


@pytest.mark.asyncio
async def test_sync_async_sdk_and_cli_end_to_end(tmp_path: Path) -> None:
    profile = tmp_path / "sdk_profile"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    wf_file = tmp_path / "approval_wf.json"
    wf_file.write_text(json.dumps(approval_workflow()), encoding="utf-8")

    with server(profile, tmp_path / "server.log", "--enable-artifacts") as port:
        client = AgentOSClient.from_local_profile(profile, port=port)
        async_client = AsyncAgentOSClient.from_local_profile(profile, port=port)

        assert client.live().status == "live"
        assert (await async_client.ready()).status == "ready"
        assert client.get_workspace().id == "local"
        assert client.sandbox_status().available is False

        # RFC 9457 structured error handling.
        with pytest.raises(AgentOSError) as err:
            client.get_workspace("nonexistent")
        assert err.value.status == 404 and err.value.code == "not_found"

        # Publish & run via SDK, verify checkpoints, traces, replay, metrics.
        rev = client.publish_workflow("release-review", json.loads(EXAMPLE.read_bytes()))
        run = client.submit_run("release-review", rev.revision)
        done = await async_client.wait_for_run(run.id)
        assert done.status == "succeeded" and done.result is not None
        assert len(client.list_checkpoints(done.id)) == 3
        assert len(client.list_traces(run_id=done.id)) == 3
        assert "resourceSpans" in client.export_otlp(done.id)
        replay = await async_client.replay_run(done.id)
        assert replay.deterministic is True

        # Memory & State via SDK.
        mem = client.create_memory(MemoryWrite(content="SDK verified rollback", source="sdk"))
        assert len(client.search_memory(MemoryQuery(query="rollback")).items) == 1
        client.delete_memory(mem.id, mem.revision)
        st = client.patch_state("sess1", StatePatch(expected_revision=0, changes={"topic": "sdk"}))
        assert st.revision == 1 and client.get_state("sess1").fields["topic"] == "sdk"

        # Evaluations & Schedules via SDK.
        eval_res = client.run_eval_suite(
            EvalSuiteRequest.model_validate_json(
                json.dumps(
                    {
                        "suite_name": "sdk-eval",
                        "workflow_id": "release-review",
                        "revision": rev.revision,
                        "cases": [
                            {
                                "id": "c1",
                                "notes": "migration rollback compatibility known issues",
                                "expected_terms": {"migration": True, "rollback": True},
                            }
                        ],
                    }
                )
            )
        )
        assert eval_res.score == 1.0
        sched = client.create_schedule(
            ScheduleCreate(
                name="sdk-sched",
                workflow_id="release-review",
                revision=rev.revision,
                interval_seconds=3600,
            )
        )
        assert client.pause_schedule(sched.id).status == "paused"
        assert client.cancel_schedule(sched.id).status == "cancelled"

        # Expanded CLI subcommands over real HTTP against the same server!
        conn = ("--url", f"http://127.0.0.1:{port}", "--data-dir", str(profile))
        pub = cli("workflows", "publish", *conn, "cli-approval", str(wf_file))
        assert pub.returncode == 0, pub.stderr
        pub_rev = json.loads(pub.stdout)["revision"]

        sub = cli("runs", "submit", *conn, "cli-approval", pub_rev, "--wait")
        assert sub.returncode == 0, sub.stderr
        run_data = json.loads(sub.stdout)
        assert run_data["status"] == "waiting_approval"

        apprs = json.loads(cli("approvals", "list", *conn, "--status", "pending").stdout)
        assert len(apprs) == 1
        dec = cli("approvals", "approve", *conn, apprs[0]["id"], "--reason", "cli ok")
        assert dec.returncode == 0, dec.stderr

        # Wait via SDK until artifact published, then inspect artifacts & metrics via CLI!
        final_run = client.wait_for_run(run_data["id"], stop_on_approval=False)
        assert final_run.status == "succeeded"

        arts = json.loads(cli("artifacts", "list", *conn, "--run-id", final_run.id).stdout)
        assert len(arts) == 1
        met = json.loads(cli("metrics", *conn).stdout)
        assert met["runs_total"] >= 2 and met["artifacts_total"] == 1
