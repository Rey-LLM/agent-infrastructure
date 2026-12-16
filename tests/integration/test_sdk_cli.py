"""Phase 9 SDK & CLI: typed sync/async client, dependency isolation, and CLI subcommands."""

from __future__ import annotations

import asyncio
import io
import json
import secrets
import shutil
import subprocess
import sys
from importlib.metadata import requires
from pathlib import Path

import pytest
from agentos import AgentOSClient, AgentOSError, AsyncAgentOSClient
from agentos.cli import _build_remote_parser, _client_from_args, main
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

        # Supply a token over a pipe without adding it to arguments or output.
        executable = shutil.which("agentos")
        assert executable is not None
        credential = (profile / "local.token").read_text().strip()
        piped = await asyncio.to_thread(
            subprocess.run,
            [executable, "runs", "list", "--url", f"http://127.0.0.1:{port}", "--token-stdin"],
            input=credential + "\n",
            text=True,
            capture_output=True,
            timeout=10,
        )
        assert piped.returncode == 0 and json.loads(piped.stdout) == []
        assert credential not in piped.stdout + piped.stderr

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


@pytest.mark.parametrize(
    "url",
    [
        "https://host.example.invalid",
        "http://localhost:8765",
        "https://127.0.0.1",
        "http://127.0.0.1:8765/other",
        "http://127.0.0.1.example.invalid",
        "http://127.0.0.1@host.example.invalid",
    ],
)
def test_cli_does_not_read_local_credentials_for_alternate_origins(url, monkeypatch, tmp_path):
    parser = _build_remote_parser()
    args = parser.parse_args(["runs", "list", "--url", url, "--data-dir", str(tmp_path)])
    (tmp_path / "local.token").write_text(secrets.token_urlsafe())

    def forbidden(*args, **kwargs):
        pytest.fail("CLI attempted local token discovery for an alternate URL")

    monkeypatch.setattr(Path, "read_text", forbidden)
    with pytest.raises(ValueError, match="Local token lookup"):
        _client_from_args(args)


def test_cli_explicit_credentials_and_transport(monkeypatch, capsys):
    parser = _build_remote_parser()
    api = "https://host.example.invalid"
    args = parser.parse_args(["runs", "list", "--url", api, "--token-stdin"])
    token = secrets.token_urlsafe()
    monkeypatch.setattr(sys, "stdin", io.StringIO(token + "\n"))
    client = _client_from_args(args)
    assert client._token == token
    with pytest.raises(ValueError, match="HTTPS"):
        AgentOSClient("http://host.example.invalid", token=token)
    with pytest.raises(ValueError, match="Invalid bearer"):
        AgentOSClient(api, token=token + "\r")
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert main(["runs", "list", "--url", api, "--token-stdin"]) == 5
    assert token not in capsys.readouterr().err


def test_sdk_rejects_http_redirects_without_following():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: list[str] = []

    class RedirectHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append(self.path)
            self.send_response(307)
            self.send_header("Location", "http://127.0.0.1/redirected")
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler) as httpd:
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            client = AgentOSClient(f"http://127.0.0.1:{httpd.server_port}", token="synthetic-token")
            with pytest.raises(AgentOSError) as exc:
                client.get_workspace("local")
            assert exc.value.status == 307
            assert exc.value.code == "redirect_denied"
            assert seen == ["/api/v1/workspaces/local"]
        finally:
            httpd.shutdown()
            worker.join()


def test_discovery_exit_status_is_opt_in(monkeypatch, capsys):
    monkeypatch.setattr(AgentOSClient, "model_discover", lambda self: [])
    monkeypatch.setattr(
        "agentos.cli._client_from_args",
        lambda args: AgentOSClient("http://127.0.0.1:8765", token="test-only"),
    )
    assert main(["models", "discover"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert main(["models", "discover", "--require-local"]) != 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == []
    assert "No configured local model" in captured.err
