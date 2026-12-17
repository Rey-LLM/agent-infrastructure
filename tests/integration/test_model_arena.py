"""Milestone 5 tests: Model Arena measured latency, tokens, cost, JSON, tools, and paid guard."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from agentos import AgentOSClient, AgentOSError
from agentos.arena import ArenaCandidateSpec, ArenaRunRequest
from agentos.models import ObjectSpec, ToolSpec
from test_local_foundation import cli, server

pytestmark = pytest.mark.providers


def _arena_mock_server() -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            model = body.get("model", "local")
            if model == "slow-local":
                time.sleep(0.03)
            if body.get("tools"):
                payload = {
                    "id": f"chatcmpl-{model}",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_arena_1",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_release_status",
                                            "arguments": json.dumps({"component": "database"}),
                                        },
                                    }
                                ],
                            },
                            "finish_reason": "tool_calls",
                        }
                    ],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 18, "total_tokens": 48},
                }
            elif body.get("response_format"):
                payload = {
                    "id": f"chatcmpl-{model}",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps({"summary": "migration ok", "ready": True}),
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 25, "completion_tokens": 12, "total_tokens": 37},
                }
            else:
                text = (
                    "Migration and rollback steps verified."
                    if model == "fast-local"
                    else "Migration steps documented."
                )
                payload = {
                    "id": f"chatcmpl-{model}",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": text},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 24,
                        "completion_tokens": 10 if model == "fast-local" else 16,
                        "total_tokens": 34 if model == "fast-local" else 40,
                    },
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


def test_model_arena_measured_comparison_paid_block_structured_and_tools(tmp_path: Path) -> None:
    srv, bport = _arena_mock_server()
    profile = tmp_path / "arena_profile"
    try:
        assert cli("init", "--data-dir", str(profile)).returncode == 0
        (profile / "gateway.json").write_text(
            json.dumps(
                {
                    "providers": {
                        "fast_local": {
                            "family": "llama_cpp",
                            "model": "fast-local",
                            "endpoint": f"http://127.0.0.1:{bport}/v1/chat/completions",
                            "context_tokens": 8192,
                            "tier": "local",
                            "quality_tier": "standard",
                            "tools": True,
                            "structured": True,
                            "price": {"version": "zero", "input_nanos": 0, "output_nanos": 0},
                        },
                        "slow_local": {
                            "family": "llama_cpp",
                            "model": "slow-local",
                            "endpoint": f"http://127.0.0.1:{bport}/v1/chat/completions",
                            "context_tokens": 8192,
                            "tier": "local",
                            "quality_tier": "high",
                            "tools": True,
                            "structured": True,
                            "price": {"version": "zero", "input_nanos": 0, "output_nanos": 0},
                        },
                        "paid_cloud": {
                            "family": "openai",
                            "model": "gpt-4.1",
                            "secret_env": "AGENTOS_KEY_ARENA_NEVER_USED",
                            "context_tokens": 32768,
                            "tier": "premium",
                            "quality_tier": "high",
                            "tools": True,
                            "structured": True,
                            "price": {
                                "version": "paid",
                                "input_nanos": 5000,
                                "output_nanos": 15000,
                            },
                        },
                    },
                    "routes": {
                        "arena-mix": {
                            "classification": "public",
                            "default_mode": "configured",
                            "candidates": ["fast_local", "slow_local", "paid_cloud"],
                        }
                    },
                    "max_calls": 30,
                    "max_tokens": 200000,
                    "max_cost_nanos": 500_000_000,
                }
            ),
            encoding="utf-8",
        )

        # Without --enable-gateway -> fails closed with 503 gateway_unavailable
        with server(profile, tmp_path / "no_gw.log") as port:
            c_off = AgentOSClient.from_local_profile(profile, port=port)
            with pytest.raises(AgentOSError) as exc_off:
                c_off.run_arena(
                    ArenaRunRequest(
                        name="off",
                        prompt="Check release",
                        candidates=(
                            ArenaCandidateSpec(
                                label="fast", route="arena-mix", provider="fast_local"
                            ),
                        ),
                    )
                )
            assert exc_off.value.status == 503 and exc_off.value.code == "gateway_unavailable"

        # With --enable-gateway -> compares local models & blocks paid candidate without consent
        with server(profile, tmp_path / "gw.log", "--enable-gateway", "--enable-ui") as port:
            client = AgentOSClient.from_local_profile(profile, port=port)

            # 1. Text + Eval scoring + Paid authorization block
            comp1 = client.run_arena(
                ArenaRunRequest(
                    name="eval-vs-paid",
                    prompt="Verify migration and rollback checklist.",
                    expected_terms={"migration": True, "rollback": True},
                    authorize_paid=False,
                    max_cost_nanos_per_candidate=500_000_000,
                    candidates=(
                        ArenaCandidateSpec(
                            label="fast-local",
                            route="arena-mix",
                            provider="fast_local",
                            routing_mode="local_only",
                        ),
                        ArenaCandidateSpec(
                            label="slow-local",
                            route="arena-mix",
                            provider="slow_local",
                            routing_mode="local_only",
                        ),
                        ArenaCandidateSpec(
                            label="paid-blocked",
                            route="arena-mix",
                            provider="paid_cloud",
                            routing_mode="configured",
                        ),
                    ),
                )
            )
            by_label = {r.label: r for r in comp1.results}
            assert by_label["fast-local"].status == "succeeded"
            assert by_label["fast-local"].total_tokens == 34
            assert by_label["fast-local"].cost_nanos == 0
            assert by_label["fast-local"].eval_score == 1.0
            assert by_label["fast-local"].eval_passed is True

            assert by_label["slow-local"].status == "succeeded"
            assert by_label["slow-local"].total_tokens == 40
            assert by_label["slow-local"].latency_ms >= 20
            assert by_label["slow-local"].eval_score == 0.5
            assert by_label["slow-local"].eval_passed is False

            assert by_label["paid-blocked"].status == "blocked"
            assert by_label["paid-blocked"].error_code == "paid_authorization_required"

            # 2. Structured output validity test
            comp_json = client.run_arena(
                ArenaRunRequest(
                    name="json-schema-check",
                    prompt="Return JSON summary and ready flag.",
                    structured_output=ObjectSpec(fields={"summary": "string", "ready": "boolean"}),
                    candidates=(
                        ArenaCandidateSpec(
                            label="fast-json",
                            route="arena-mix",
                            provider="fast_local",
                            routing_mode="free_only",
                        ),
                    ),
                )
            )
            assert comp_json.results[0].status == "succeeded"
            assert comp_json.results[0].structured_valid is True
            assert comp_json.results[0].structured_output == {
                "summary": "migration ok",
                "ready": True,
            }

            # 3. Tool-calling validity test
            comp_tools = client.run_arena(
                ArenaRunRequest(
                    name="tool-call-check",
                    prompt="Call lookup_release_status for database.",
                    tools=(
                        ToolSpec(
                            name="lookup_release_status",
                            description="Check release component status",
                            parameters=ObjectSpec(fields={"component": "string"}),
                        ),
                    ),
                    candidates=(
                        ArenaCandidateSpec(
                            label="fast-tools",
                            route="arena-mix",
                            provider="fast_local",
                            routing_mode="free_only",
                        ),
                    ),
                )
            )
            assert comp_tools.results[0].status == "succeeded"
            assert comp_tools.results[0].tool_calls_count == 1
            assert comp_tools.results[0].tool_calls_valid is True
            assert comp_tools.results[0].tool_calls[0].arguments == {"component": "database"}

            # 4. Persistence & history
            listed = client.list_arena_runs()
            assert len(listed) == 3
            fetched = client.get_arena_run(comp1.id)
            assert fetched.id == comp1.id and len(fetched.results) == 3
    finally:
        srv.shutdown()
        srv.server_close()
