"""Milestone 6 security & reliability tests: RBAC, cross-workspace isolation, tools, concurrency."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from agentos.agents import AgentSpec
from agentos_server.agent_studio import AgentRepository, AgentRuntime
from agentos_server.api import create_app
from agentos_server.auth import HostedIdentityConfig
from agentos_server.broker import ToolRegistry
from agentos_server.database import migrate, postgres_engine, sqlite_engine, storage, workspaces
from agentos_server.profile import LocalProfile, LocalProfileError
from agentos_server.providers.config import load_config
from agentos_server.teams import TeamRepository
from test_local_foundation import write_private_json
from test_operations_deployment import _make_jwt
from test_postgres_foundation import postgres_url as postgres_url

pytestmark = pytest.mark.security_approval


def _simple_agent_payload(name: str = "Sec Agent") -> dict[str, object]:
    return {
        "schema_version": 1,
        "name": name,
        "description": "Security boundary verification agent.",
        "role": "Auditor",
        "instructions": "Inspect release notes safely.",
        "execution_mode": "offline_demo",
        "routing_mode": "free_only",
        "tools": ["read_notes"],
        "capabilities": ["read"],
        "budget": {
            "max_tokens_per_run": 2048,
            "max_cost_nanos_per_run": 0,
            "max_tool_calls": 2,
            "max_steps": 3,
        },
    }


@pytest.mark.asyncio
async def test_hosted_rbac_and_cross_workspace_isolation_for_studio_playground_teams_arena(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "test-hosted-studio-secret-32bytes-minimum!"
    monkeypatch.setenv("AGENTOS_AUTH_TEST_STUDIO_JWT", secret)
    hosted = HostedIdentityConfig(
        issuer="https://issuer.test",
        audience="agentos-api",
        algorithm="HS256",
        secret_env="AGENTOS_AUTH_TEST_STUDIO_JWT",
        allowed_hosts=("127.0.0.1:8765",),
    )

    db_path = tmp_path / "rbac_studio.sqlite3"
    engine = sqlite_engine(db_path)
    async with storage(engine):
        await migrate(engine)
        async with engine.begin() as db:
            await db.execute(
                workspaces.insert(),
                [
                    {"id": "ws-alpha", "name": "Alpha"},
                    {"id": "ws-beta", "name": "Beta"},
                ],
            )

        app = create_app(
            None,
            8765,
            hashlib.sha256(b"hosted").digest(),
            hosted_auth=hosted,
            engine_override=engine,
        )

        alpha_op = _make_jwt(
            secret, iss="https://issuer.test", workspace_id="ws-alpha", sub="alice", role="operator"
        )
        alpha_viewer = _make_jwt(
            secret, iss="https://issuer.test", workspace_id="ws-alpha", sub="bob", role="viewer"
        )
        beta_op = _make_jwt(
            secret,
            iss="https://issuer.test",
            workspace_id="ws-beta",
            sub="mallory",
            role="operator",
        )

        def hdr(tok: str, extra: dict[str, str] | None = None) -> dict[str, str]:
            base = {"Host": "127.0.0.1:8765", "Authorization": f"Bearer {tok}"}
            if extra:
                base.update(extra)
            return base

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as http:
            # 1. Viewer role cannot publish agents, instantiate templates, or run arena
            r_view_pub = await http.post(
                "/api/v1/agents/viewer-denied/revisions",
                headers=hdr(alpha_viewer),
                json=_simple_agent_payload(),
            )
            assert r_view_pub.status_code == 403

            r_view_tpl = await http.post(
                "/api/v1/agent-templates/programming-assistant/instantiate",
                headers=hdr(alpha_viewer),
                json={"execution_mode": "offline_demo"},
            )
            assert r_view_tpl.status_code == 403

            r_view_arena = await http.post(
                "/api/v1/arena/runs",
                headers=hdr(alpha_viewer),
                json={
                    "prompt": "test",
                    "route": "default",
                    "candidates": [{"provider": "mock"}],
                },
            )
            assert r_view_arena.status_code == 403

            # 2. Alpha operator creates agent, playground session, approval turn, and team
            r_ag = await http.post(
                "/api/v1/agents/alpha-agent/revisions",
                headers=hdr(alpha_op),
                json=_simple_agent_payload("Alpha Agent"),
            )
            assert r_ag.status_code == 201
            ag_rev = r_ag.json()["revision"]

            # Gated agent for RBAC approve check
            gated_payload = _simple_agent_payload("Gated Alpha")
            gated_payload["approval"] = {
                "require_approval": True,
                "approval_tools": ["read_notes"],
                "ttl_seconds": 3600,
            }
            r_gated = await http.post(
                "/api/v1/agents/gated-alpha/revisions",
                headers=hdr(alpha_op),
                json=gated_payload,
            )
            assert r_gated.status_code == 201
            gated_rev = r_gated.json()["revision"]

            r_sess = await http.post(
                "/api/v1/playground/sessions",
                headers=hdr(alpha_op),
                json={"agent_id": "gated-alpha", "agent_revision": gated_rev},
            )
            assert r_sess.status_code == 201
            sess_id = r_sess.json()["id"]

            r_turn = await http.post(
                f"/api/v1/playground/sessions/{sess_id}/turns",
                headers=hdr(alpha_op),
                json={"message": "Check notes"},
            )
            assert r_turn.status_code == 200 and r_turn.json()["status"] == "waiting_approval"
            turn_id = r_turn.json()["id"]

            # Viewer in SAME workspace CANNOT approve paused turn (403)
            r_view_appr = await http.post(
                f"/api/v1/playground/turns/{turn_id}/approve",
                headers=hdr(alpha_viewer),
                json={"decision": "approve"},
            )
            assert r_view_appr.status_code == 403

            # Beta operator in another workspace cannot read, export, duplicate, or approve Alpha
            assert (
                await http.get(
                    f"/api/v1/agents/alpha-agent/revisions/{ag_rev}", headers=hdr(beta_op)
                )
            ).status_code == 404
            assert (
                await http.get(
                    f"/api/v1/agents/alpha-agent/revisions/{ag_rev}/export", headers=hdr(beta_op)
                )
            ).status_code == 404
            assert (
                await http.post(
                    "/api/v1/agents/alpha-agent/duplicate",
                    headers=hdr(beta_op),
                    json={"new_agent_id": "stolen-copy"},
                )
            ).status_code == 404
            assert (
                await http.get(f"/api/v1/playground/sessions/{sess_id}", headers=hdr(beta_op))
            ).status_code == 404
            assert (
                await http.get(
                    f"/api/v1/playground/sessions/{sess_id}/report", headers=hdr(beta_op)
                )
            ).status_code == 404
            assert (
                await http.post(
                    f"/api/v1/playground/turns/{turn_id}/approve",
                    headers=hdr(beta_op),
                    json={"decision": "approve"},
                )
            ).status_code == 404

            # Beta operator CANNOT reference Alpha's agent inside a Beta team!
            r_cross_team = await http.post(
                "/api/v1/teams/cross-ws/revisions",
                headers=hdr(beta_op),
                json={
                    "schema_version": 1,
                    "name": "Cross Workspace Attempt",
                    "pattern": "sequential",
                    "members": [
                        {
                            "member_id": "m1",
                            "agent_id": "alpha-agent",
                            "agent_revision": ag_rev,
                            "role": "worker",
                        },
                        {
                            "member_id": "m2",
                            "agent_id": "alpha-agent",
                            "agent_revision": ag_rev,
                            "role": "worker",
                        },
                    ],
                },
            )
            assert r_cross_team.status_code == 404

            # Alpha operator CAN list & approve own workspace resources
            assert len((await http.get("/api/v1/agents", headers=hdr(alpha_viewer))).json()) == 2
            assert len((await http.get("/api/v1/agents", headers=hdr(beta_op))).json()) == 0
            r_ok_appr = await http.post(
                f"/api/v1/playground/turns/{turn_id}/approve",
                headers=hdr(alpha_op),
                json={"decision": "approve"},
            )
            assert r_ok_appr.status_code == 200 and r_ok_appr.json()["status"] == "succeeded"

            # Duplicate JSON keys & unknown fields rejected strictly (422)
            r_dup_json = await http.post(
                "/api/v1/agents/dup-json/revisions",
                headers=hdr(alpha_op, {"Content-Type": "application/json"}),
                content=b'{"name":"a","name":"b"}',
            )
            assert r_dup_json.status_code == 422

            bad_extra = _simple_agent_payload()
            bad_extra["unauthorized_shell"] = True
            r_extra = await http.post(
                "/api/v1/agents/extra-field/revisions",
                headers=hdr(alpha_op),
                json=bad_extra,
            )
            assert r_extra.status_code == 422


@pytest.mark.asyncio
async def test_unauthorized_tool_pin_rejection_and_cancel_flag_cleanup(tmp_path: Path) -> None:
    # Unpinned MCP tool must be rejected by AgentSpec validation
    with pytest.raises(ValueError, match="tool_revisions"):
        AgentSpec.model_validate_json(
            json.dumps(
                {
                    "schema_version": 1,
                    "name": "Unpinned MCP",
                    "role": "Tester",
                    "instructions": "Use MCP tool.",
                    "tools": ["mcp_demo_tool"],
                    "capabilities": ["read"],
                }
            )
        )

    # Wrong manifest digest pin fails closed with tool_denied and leaves zero leaked flags
    db_path = tmp_path / "tool_pin.sqlite3"
    engine = sqlite_engine(db_path)
    async with storage(engine):
        await migrate(engine, create_local_workspace=True)
        spec = AgentSpec.model_validate_json(
            json.dumps(
                {
                    "schema_version": 1,
                    "name": "Wrong Pin Agent",
                    "role": "Auditor",
                    "instructions": "Run tool.",
                    "tools": ["read_notes"],
                    "tool_revisions": {"read_notes": "0" * 64},
                    "capabilities": ["read"],
                }
            )
        )
        async with engine.begin() as db:
            rev, _ = await AgentRepository(db, "local").publish(
                "wrong-pin", spec, actor_id="local-owner", request_id=uuid4().hex
            )
        runtime = AgentRuntime(engine, ToolRegistry(enabled=True))
        status, _, _, _, traces, _, meta = await runtime.execute_standalone(
            workspace_id="local",
            actor_id="local-owner",
            agent=rev,
            message="Run check",
            request_id=uuid4().hex,
        )
        assert status == "failed" and meta["error_code"] == "tool_denied"
        assert traces[0].state == "denied"
        assert runtime._cancel_flags == {}


def test_private_gateway_json_permissions_regression(tmp_path: Path) -> None:
    """Verify write_private_json enforces 0o600 gateway.json and POSIX fails closed on 0o644."""
    profile_dir = tmp_path / "perm_profile"
    profile = LocalProfile.resolve(profile_dir)
    profile.ensure_directory(create=True)
    payload = {
        "providers": {
            "local_zero": {
                "family": "llama_cpp",
                "model": "test-local",
                "endpoint": "http://127.0.0.1:8080/v1/chat/completions",
                "context_tokens": 4096,
                "price": {"version": "zero", "input_nanos": 0, "output_nanos": 0},
            }
        },
        "routes": {"default": {"classification": "local", "candidates": ["local_zero"]}},
        "max_calls": 10,
        "max_tokens": 10000,
        "max_cost_nanos": 0,
    }
    gw_path = write_private_json(profile_dir / "gateway.json", payload)
    loaded = load_config(profile)
    assert "default" in loaded.routes
    if os.name != "nt":
        assert stat.S_IMODE(gw_path.stat().st_mode) == 0o600
        gw_path.chmod(0o644)
        with pytest.raises(LocalProfileError):
            load_config(profile)


@pytest.mark.requires_services
@pytest.mark.asyncio
async def test_postgres_agent_studio_and_team_workspace_isolation(postgres_url) -> None:  # type: ignore[no-untyped-def]
    ws_a, ws_b = uuid4().hex, uuid4().hex
    async with storage(postgres_engine(postgres_url)) as engine:
        await migrate(engine)
        async with engine.begin() as db:
            await db.execute(
                workspaces.insert(),
                [{"id": ws_a, "name": "PG Alpha"}, {"id": ws_b, "name": "PG Beta"}],
            )
        spec = AgentSpec.model_validate_json(json.dumps(_simple_agent_payload("PG Agent")))

        async def _pub() -> tuple[int, bool]:
            async with engine.begin() as db:
                rev, created = await AgentRepository(db, ws_a).publish(
                    "pg-agent", spec, actor_id="alice", request_id=uuid4().hex
                )
                return rev.version, created

        res = await asyncio.gather(_pub(), _pub())
        assert sorted(r[1] for r in res) == [False, True]
        assert all(r[0] == 1 for r in res)

        async with engine.connect() as db:
            assert await AgentRepository(db, ws_a).get("pg-agent") is not None
            assert await AgentRepository(db, ws_b).get("pg-agent") is None
            assert await TeamRepository(db, ws_b).list_teams() == []
