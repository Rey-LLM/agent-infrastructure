"""Milestone 4 integration tests: 8 ready-to-run Agent & Team Templates (offline + local model)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from agentos import AgentOSClient, AgentOSError
from agentos.agents import AgentTemplateInstantiateRequest, PlaygroundTurnRequest
from agentos.teams import TeamRunRequest
from test_local_foundation import cli, server

pytestmark = pytest.mark.orchestration

EXPECTED_TEMPLATE_IDS = {
    "programming-assistant",
    "code-reviewer",
    "research-assistant",
    "document-analyst",
    "software-testing-agent",
    "technical-docs-writer",
    "multi-agent-project-planner",
    "release-readiness-reviewer",
}


def _local_model_mock() -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            payload = {
                "id": "chatcmpl-tpl-1",
                "model": body.get("model", "local-coder"),
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "Real local model response: bounded retry helper ready.",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 28, "completion_tokens": 14, "total_tokens": 42},
            }
            data = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, port


def test_all_eight_templates_offline_demo_and_local_model_mode(tmp_path: Path) -> None:
    srv, bport = _local_model_mock()
    profile = tmp_path / "tpl_profile"
    try:
        assert cli("init", "--data-dir", str(profile)).returncode == 0
        (profile / "gateway.json").write_text(
            json.dumps(
                {
                    "providers": {
                        "local_coder": {
                            "family": "llama_cpp",
                            "model": "qwen2.5-coder-7b",
                            "endpoint": f"http://127.0.0.1:{bport}/v1/chat/completions",
                            "context_tokens": 8192,
                            "tier": "local",
                            "quality_tier": "standard",
                            "streaming": False,
                            "structured": True,
                            "price": {"version": "zero", "input_nanos": 0, "output_nanos": 0},
                        }
                    },
                    "routes": {
                        "local-dev": {
                            "classification": "local",
                            "default_mode": "local_only",
                            "candidates": ["local_coder"],
                        }
                    },
                    "max_calls": 20,
                    "max_tokens": 100000,
                    "max_cost_nanos": 0,
                }
            ),
            encoding="utf-8",
        )

        with server(profile, tmp_path / "tpl.log", "--enable-gateway", "--enable-ui") as port:
            client = AgentOSClient.from_local_profile(profile, port=port)
            templates = client.list_agent_templates()
            assert {t.id for t in templates} == EXPECTED_TEMPLATE_IDS

            # Instantiate and verify offline demo execution for every template
            for tpl in templates:
                res = client.instantiate_agent_template(
                    tpl.id, AgentTemplateInstantiateRequest(execution_mode="offline_demo")
                )
                assert res.execution_mode == "offline_demo"
                if tpl.kind == "team":
                    assert res.team_id is not None and len(res.member_agents) == 3
                    trun = client.run_team(
                        TeamRunRequest(
                            team_id=res.team_id,
                            team_revision=res.team_revision,
                            task=tpl.sample_prompt,
                        ),
                        idempotency_key=f"tpl-{tpl.id}",
                    )
                    assert trun.status == "succeeded" and trun.execution_mode == "offline_demo"
                    assert len(trun.handoffs) == 4
                else:
                    turn = client.run_agent(
                        res.agent.agent_id,
                        PlaygroundTurnRequest(message=tpl.sample_prompt),
                        revision=res.agent.revision,
                    )
                    if tpl.id == "release-readiness-reviewer":
                        # Release readiness reviewer requires human approval before proceeding!
                        assert turn.status == "waiting_approval"
                        approved = client.approve_playground_turn(turn.id, "approve")
                        assert approved.status == "succeeded"
                        assert approved.execution_mode == "offline_demo"
                    else:
                        assert turn.status == "succeeded", f"{tpl.id} failed: {turn.error_code}"
                        assert turn.execution_mode == "offline_demo"
                        assert turn.assistant_message and "[OFFLINE DEMO" in turn.assistant_message

            # Require explicit model_route when instantiating in model_gateway mode
            with pytest.raises(AgentOSError) as exc_req:
                client.instantiate_agent_template(
                    "programming-assistant",
                    AgentTemplateInstantiateRequest(execution_mode="model_gateway"),
                )
            assert exc_req.value.status == 422 and exc_req.value.code == "model_route_required"

            # Instantiate Programming Assistant with authorized local model & verify real inference!
            live_res = client.instantiate_agent_template(
                "programming-assistant",
                AgentTemplateInstantiateRequest(
                    agent_id="local-prog-assistant",
                    execution_mode="model_gateway",
                    model_route="local-dev",
                    routing_mode="local_only",
                ),
            )
            assert live_res.execution_mode == "model_gateway"
            live_turn = client.run_agent(
                live_res.agent.agent_id,
                PlaygroundTurnRequest(message="Write a retry helper."),
                revision=live_res.agent.revision,
            )
            assert live_turn.status == "succeeded", f"Live failed: {live_turn.error_code}"
            assert live_turn.execution_mode == "model_gateway"
            assert live_turn.provider == "local_coder"
            assert live_turn.input_tokens == 28 and live_turn.output_tokens == 14
            assert (
                live_turn.assistant_message
                == "Real local model response: bounded retry helper ready."
            )
    finally:
        srv.shutdown()
        srv.server_close()
