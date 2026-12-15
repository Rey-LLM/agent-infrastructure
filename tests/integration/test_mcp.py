"""Scoped MCP client and server transports: lifecycle, pinning, drift, revocation, disconnect."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from agentos.workflows import WorkflowSpec
from agentos_server.broker import ToolRegistry, inspect_tools
from agentos_server.database import jobs
from agentos_server.fixture import ChecklistModel
from agentos_server.fixture_worker import run_one
from agentos_server.mcp_client import (
    McpConfig,
    _devnull,
    activate_mcp,
    load_mcp_config,
    mcp_schema_digest,
)
from agentos_server.mcp_server import EMPTY_SCHEMA
from agentos_server.profile import LocalProfile, LocalProfileError
from agentos_server.run_repository import RunRepository
from agentos_server.workflow import InvalidWorkflow, compile_workflow
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from test_local_foundation import cli, get, request, server
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine
from test_scheduler import submit
from test_tool_broker import spec

pytestmark = pytest.mark.mcp_tools
FIXTURE_SCRIPT = Path(__file__).resolve().with_name("mcp_fixture_server.py")
FIXTURE_SCHEMA_DIGEST = mcp_schema_digest(
    "fixture_notes",
    "Read trusted fixture release notes.",
    {"type": "object", "properties": {}, "additionalProperties": False},
)
SERVER_NOTES_DIGEST = mcp_schema_digest(
    "read_notes",
    "Read bundled release notes for the local workspace.",
    EMPTY_SCHEMA,
)


def _write_mcp(profile: LocalProfile, payload: dict[str, object]) -> None:
    path = profile.directory / "mcp.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)


def _stdio_config(fixture_dir: Path, *, schema_sha256: str = FIXTURE_SCHEMA_DIGEST) -> McpConfig:
    return McpConfig.model_validate_json(
        json.dumps(
            {
                "servers": [
                    {
                        "name": "local_fixture",
                        "transport": "stdio",
                        "command": sys.executable,
                        "args": [str(FIXTURE_SCRIPT)],
                        "env_allowlist": ["AGENTOS_MCP_FIXTURE_DIR"],
                        "tools": [
                            {
                                "name": "mcp_notes",
                                "remote_tool": "fixture_notes",
                                "schema_sha256": schema_sha256,
                            }
                        ],
                    }
                ]
            }
        )
    )


def test_unpinned_mcp_tool_rejected() -> None:
    graph = WorkflowSpec.model_validate_json(json.dumps(spec(tools=["mcp_notes"])))
    with pytest.raises(InvalidWorkflow, match="Pin the approved"):
        compile_workflow(graph)


@pytest.mark.parametrize(
    "bad_server",
    [
        {
            "name": "remote",
            "transport": "streamable_http",
            "url": "https://example.com/mcp",
            "tools": [
                {
                    "name": "mcp_notes",
                    "remote_tool": "fixture_notes",
                    "schema_sha256": FIXTURE_SCHEMA_DIGEST,
                }
            ],
        },
        {
            "name": "bad_stdio",
            "transport": "stdio",
            "url": "http://127.0.0.1:9999/mcp",
            "tools": [
                {
                    "name": "mcp_notes",
                    "remote_tool": "fixture_notes",
                    "schema_sha256": FIXTURE_SCHEMA_DIGEST,
                }
            ],
        },
        {
            "name": "bad_query",
            "transport": "streamable_http",
            "url": "http://127.0.0.1:9999/mcp?token=abc",
            "tools": [
                {
                    "name": "mcp_notes",
                    "remote_tool": "fixture_notes",
                    "schema_sha256": FIXTURE_SCHEMA_DIGEST,
                }
            ],
        },
    ],
)
def test_mcp_config_rejects_unapproved_transports(
    tmp_path: Path, bad_server: dict[str, object]
) -> None:
    profile = LocalProfile.resolve(tmp_path / "local")
    profile.ensure_directory(create=True)
    _write_mcp(profile, {"servers": [bad_server]})
    with pytest.raises(LocalProfileError):
        load_mcp_config(profile)


@pytest.mark.asyncio
async def test_stdio_mcp_discovery_rejects_wrong_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture_dir = tmp_path / "flags"
    fixture_dir.mkdir()
    monkeypatch.setenv("AGENTOS_MCP_FIXTURE_DIR", str(fixture_dir))
    config = _stdio_config(fixture_dir, schema_sha256="0" * 64)
    registry = ToolRegistry()
    with pytest.raises(LocalProfileError):
        await activate_mcp(config, registry)
    assert "mcp_notes" not in registry.handlers


@pytest.mark.asyncio
async def test_stdio_mcp_lifecycle_drift_disconnect_and_revocation(
    engine: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture_dir = tmp_path / "flags"
    fixture_dir.mkdir()
    monkeypatch.setenv("AGENTOS_MCP_FIXTURE_DIR", str(fixture_dir))
    config = _stdio_config(fixture_dir)
    registry = ToolRegistry()
    registered = await activate_mcp(config, registry)
    assert len(registered) == 1
    manifest = registry.manifests["mcp_notes"]
    assert manifest.mcp is not None
    assert manifest.mcp.transport == "stdio"
    assert manifest.mcp.schema_sha256 == FIXTURE_SCHEMA_DIGEST

    graph = spec(tools=["mcp_notes"], tool_revision=manifest.digest, required_terms=["rollback"])

    # 1. Happy path: negotiated lifecycle, verified schema, receipt persisted.
    key = await submit(engine, graph)
    assert await run_one(engine, "worker", ChecklistModel(), registry)
    async with engine.connect() as db:  # type: ignore[attr-defined]
        view = await RunRepository(db, key.workspace).get(key.run_id)
        assert view is not None and view.status == "succeeded"
        assert view.result is not None and view.result.findings[0].present
        (op,) = await inspect_tools(db, key)
        assert op.state == "succeeded" and op.output_digest is not None

    # 2. Runtime schema drift (rug pull): denied before call_tool executes.
    called_flag = fixture_dir / "called"
    called_flag.unlink(missing_ok=True)
    (fixture_dir / "drift").write_text("1", encoding="utf-8")
    try:
        drift_key = await submit(engine, graph)
        assert await run_one(engine, "worker", ChecklistModel(), registry)
        async with engine.connect() as db:  # type: ignore[attr-defined]
            view = await RunRepository(db, drift_key.workspace).get(drift_key.run_id)
            assert view is not None and view.status == "failed"
            assert view.error_code == "tool_denied"
            (op,) = await inspect_tools(db, drift_key)
            assert op.state == "failed" and op.reason == "tool_denied"
            assert not called_flag.exists()
    finally:
        (fixture_dir / "drift").unlink(missing_ok=True)

    # 3. Abrupt disconnect mid-call -> retryable failure, second attempt succeeds.
    (fixture_dir / "disconnect_once").write_text("1", encoding="utf-8")
    drop_key = await submit(engine, graph)
    assert await run_one(engine, "worker", ChecklistModel(), registry)
    async with engine.begin() as db:  # type: ignore[attr-defined]
        (op,) = await inspect_tools(db, drop_key)
        assert op.state == "failed" and op.reason == "tool_disconnected"
        await db.execute(jobs.update().where(drop_key.steps).values(available_at=0))
    assert await run_one(engine, "retry-worker", ChecklistModel(), registry)
    async with engine.connect() as db:  # type: ignore[attr-defined]
        view = await RunRepository(db, drop_key.workspace).get(drop_key.run_id)
        assert view is not None and view.status == "succeeded"
        first, second = await inspect_tools(db, drop_key)
        assert first.state == "failed" and second.state == "succeeded"

    # 4. Revocation denies dispatch before invocation.
    registry.revoke("mcp_notes")
    revoked_key = await submit(engine, graph)
    assert await run_one(engine, "worker", ChecklistModel(), registry)
    async with engine.connect() as db:  # type: ignore[attr-defined]
        view = await RunRepository(db, revoked_key.workspace).get(revoked_key.run_id)
        assert view is not None and view.status == "failed"
        (op,) = await inspect_tools(db, revoked_key)
        assert op.state == "rejected" and op.dispatched_at is None


@pytest.mark.asyncio
async def test_streamable_http_mcp_server_and_client_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server_profile = tmp_path / "server_profile"
    assert cli("init", "--data-dir", str(server_profile)).returncode == 0
    server_token = (server_profile / "local.token").read_text(encoding="ascii").strip()
    server_auth = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {server_token}",
    }

    with server(server_profile, tmp_path / "server.log", "--enable-mcp-server") as server_port:
        # Unauthenticated MCP requests are rejected with 401.
        status, headers, body = request(
            server_port,
            "POST",
            "/mcp",
            {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
            b"{}",
        )
        assert status == 401 and body["code"] == "unauthenticated"
        assert {k.lower(): v for k, v in headers.items()}.get("www-authenticate") == "Bearer"

        # Store a private memory item so search_memory over MCP sees scoped data.
        mem_status, _, _ = request(
            server_port,
            "POST",
            "/api/v1/memory",
            server_auth,
            json.dumps({"content": "MCP Streamable HTTP verified", "source": "mcp"}).encode(),
        )
        assert mem_status == 201

        # Connect with official Streamable HTTP MCP client.
        url = f"http://127.0.0.1:{server_port}/mcp"
        async with (
            httpx.AsyncClient(
                headers={"Authorization": f"Bearer {server_token}"},
                follow_redirects=False,
                trust_env=False,
            ) as http_client,
            streamable_http_client(url, http_client=http_client) as (read_s, write_s, _),
            ClientSession(read_s, write_s) as session,
        ):
            init = await session.initialize()
            assert init.capabilities.tools is not None
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            assert {
                "read_notes",
                "list_tools",
                "search_memory",
                "list_workflows",
                "list_runs",
                "get_run",
                "list_approvals",
                "get_metrics",
            }.issubset(names)
            resources = await session.list_resources()
            res_uris = {str(r.uri) for r in resources.resources}
            assert "agentos://workspace/metrics" in res_uris
            metrics_res = await session.read_resource(resources.resources[0].uri)
            assert metrics_res.contents
            prompts = await session.list_prompts()
            assert any(p.name == "release_review_checklist" for p in prompts.prompts)
            prompt_res = await session.get_prompt(
                "release_review_checklist", {"release_name": "v0.1.0"}
            )
            assert "v0.1.0" in prompt_res.messages[0].content.text
            notes_result = await session.call_tool("read_notes", {})
            assert not notes_result.isError
            assert "migration" in notes_result.content[0].text.casefold()
            mem_result = await session.call_tool("search_memory", {"query": "Streamable"})
            assert not mem_result.isError
            assert "MCP Streamable HTTP verified" in mem_result.content[0].text

        # Now start a second AgentOS server acting as an MCP Streamable HTTP client!
        client_profile = tmp_path / "client_profile"
        assert cli("init", "--data-dir", str(client_profile)).returncode == 0
        client_token = (client_profile / "local.token").read_text(encoding="ascii").strip()
        client_auth = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {client_token}",
        }
        monkeypatch.setenv("AGENTOS_KEY_MCP_LOCAL", server_token)
        _write_mcp(
            LocalProfile.resolve(client_profile),
            {
                "servers": [
                    {
                        "name": "peer_local",
                        "transport": "streamable_http",
                        "url": url,
                        "secret_env": "AGENTOS_KEY_MCP_LOCAL",
                        "tools": [
                            {
                                "name": "mcp_peer_notes",
                                "remote_tool": "read_notes",
                                "schema_sha256": SERVER_NOTES_DIGEST,
                            }
                        ],
                    }
                ]
            },
        )
        with server(client_profile, tmp_path / "client.log", "--enable-mcp") as client_port:
            catalog = {
                item["name"]: item for item in get(client_port, "/api/v1/tools", client_auth)[2]
            }
            assert "mcp_peer_notes" in catalog
            assert catalog["mcp_peer_notes"]["enabled"] is True
            assert catalog["mcp_peer_notes"]["mcp"]["transport"] == "streamable_http"

            graph = spec(
                tools=["mcp_peer_notes"],
                tool_revision=catalog["mcp_peer_notes"]["digest"],
                required_terms=["migration"],
            )
            rev = request(
                client_port,
                "POST",
                "/api/v1/workflows/mcp-peer/revisions",
                client_auth,
                json.dumps(graph).encode(),
            )[2]["revision"]
            submit_status, meta, _ = request(
                client_port,
                "POST",
                "/api/v1/runs",
                client_auth | {"Idempotency-Key": uuid4().hex},
                json.dumps({"workflow_id": "mcp-peer", "revision": rev}).encode(),
            )
            assert submit_status == 202
            run_url = meta["location"]
            deadline = time.monotonic() + 8
            run_view: dict[str, object] = {}
            while time.monotonic() < deadline:
                run_view = get(client_port, run_url, client_auth)[2]
                if run_view["status"] in {"succeeded", "failed"}:
                    break
                await asyncio.sleep(0.05)
            assert run_view["status"] == "succeeded"
            ops = get(client_port, run_url + "/tools", client_auth)[2]
            assert len(ops) == 1 and ops[0]["state"] == "succeeded"


@pytest.mark.asyncio
async def test_cli_stdio_mcp_server(tmp_path: Path) -> None:
    profile = tmp_path / "mcp_cli"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    executable = shutil.which("agentos")
    assert executable is not None
    params = StdioServerParameters(
        command=executable,
        args=["mcp-serve", "--profile", "local", "--data-dir", str(profile)],
    )
    with _devnull() as devnull:
        async with (
            stdio_client(params, errlog=devnull) as (read_s, write_s),
            ClientSession(read_s, write_s) as session,
        ):
            init = await session.initialize()
            assert init.capabilities.tools is not None
            listed = await session.list_tools()
            assert {"read_notes", "list_tools", "search_memory", "get_metrics"}.issubset(
                {t.name for t in listed.tools}
            )
            res = await session.call_tool("read_notes", {})
            assert not res.isError and "migration" in res.content[0].text.casefold()
