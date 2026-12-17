"""Milestone 2 integration tests: Agent Playground streaming, memory, approvals, cancel, reports."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from agentos import AgentOSClient, AgentOSError
from agentos.agents import (
    AgentApprovalPolicy,
    AgentSpec,
    PlaygroundSessionCreate,
    PlaygroundTurnRequest,
)
from test_local_foundation import cli, server

pytestmark = pytest.mark.orchestration


def _streaming_mock_server() -> tuple[ThreadingHTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return None

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
            model = body.get("model", "local-stream")
            if body.get("stream"):
                chunks = [
                    {
                        "id": "chatcmpl-s1",
                        "model": model,
                        "choices": [
                            {"index": 0, "delta": {"content": "Streamed "}, "finish_reason": None}
                        ],
                    },
                    {
                        "id": "chatcmpl-s1",
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": "verified reply."},
                                "finish_reason": "stop",
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-s1",
                        "model": model,
                        "choices": [],
                        "usage": {"prompt_tokens": 31, "completion_tokens": 12, "total_tokens": 43},
                    },
                ]
                encoded = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
                data = encoded.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            payload = {
                "id": "chatcmpl-ns1",
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Non-stream reply."},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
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


def test_playground_history_session_memory_approvals_cancel_retry_and_report(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "pg_profile"
    assert cli("init", "--data-dir", str(profile)).returncode == 0

    with server(profile, tmp_path / "pg1.log", "--enable-ui") as port:
        client = AgentOSClient.from_local_profile(profile, port=port)

        # Agent 1: Offline demo with tool + auto session memory
        spec = AgentSpec.model_validate_json(
            json.dumps(
                {
                    "schema_version": 1,
                    "name": "Playground Assistant",
                    "role": "Operations helper",
                    "instructions": "Inspect bundled notes and summarize findings.",
                    "execution_mode": "offline_demo",
                    "tools": ["read_notes"],
                    "capabilities": ["read"],
                    "budget": {
                        "max_tokens_per_run": 2048,
                        "max_cost_nanos_per_run": 0,
                        "max_tool_calls": 2,
                        "max_steps": 3,
                    },
                }
            )
        )
        rev = client.publish_agent("pg-helper", spec)
        session = client.create_playground_session(
            PlaygroundSessionCreate(
                agent_id="pg-helper", agent_revision=rev.revision, title="Release chat"
            )
        )

        # Stream turn 1 over SSE
        events = list(
            client.stream_playground_turn(
                session.id, PlaygroundTurnRequest(message="Check migration notes.")
            )
        )
        event_types = [ev.type for ev in events]
        assert "status" in event_types
        assert "tool_call" in event_types
        assert "delta" in event_types
        assert event_types[-1] == "completed"
        turn1 = events[-1].turn
        assert turn1 is not None and turn1.status == "succeeded"
        assert turn1.tool_calls[0].tool == "read_notes"
        assert turn1.tool_calls[0].state == "succeeded"

        # Retry turn 1 creates linked turn 2
        retry_turn = client.retry_playground_turn(turn1.id)
        assert retry_turn.parent_turn_id == turn1.id
        assert retry_turn.turn_index == 2 and retry_turn.status == "succeeded"

        # Secret message rejected cleanly
        with pytest.raises(AgentOSError) as exc_sec:
            client.send_playground_turn(
                session.id, PlaygroundTurnRequest(message="Token AKIAIOSFODNN7EXAMPLE")
            )
        assert exc_sec.value.status == 422 and exc_sec.value.code == "secret_detected"

        # Agent 2: Approval-gated agent (pause -> deny, pause -> cancel, pause -> approve)
        gated_spec = spec.model_copy(
            update={
                "name": "Gated Agent",
                "approval": AgentApprovalPolicy(
                    require_approval=True,
                    approval_tools=("read_notes",),
                    ttl_seconds=3600,
                ),
            }
        )
        gated_rev = client.publish_agent("gated-agent", gated_spec)
        gated_sess = client.create_playground_session(
            PlaygroundSessionCreate(agent_id="gated-agent", agent_revision=gated_rev.revision)
        )

        paused1 = client.send_playground_turn(
            gated_sess.id, PlaygroundTurnRequest(message="Run gated check 1")
        )
        assert paused1.status == "waiting_approval"
        denied = client.approve_playground_turn(paused1.id, "deny", reason="Needs ticket")
        assert denied.status == "failed" and denied.error_code == "approval_denied"
        assert denied.diagnosis is not None and denied.diagnosis.category == "approval_denied"

        paused2 = client.send_playground_turn(
            gated_sess.id, PlaygroundTurnRequest(message="Run gated check 2")
        )
        assert paused2.status == "waiting_approval"
        cancelled = client.cancel_playground_turn(paused2.id)
        assert cancelled.status == "cancelled"

        paused3 = client.send_playground_turn(
            gated_sess.id, PlaygroundTurnRequest(message="Run gated check 3")
        )
        assert paused3.status == "waiting_approval"
        approved = client.approve_playground_turn(paused3.id, "approve", reason="Looks safe")
        assert approved.status == "succeeded"
        assert approved.tool_calls and approved.tool_calls[0].state == "succeeded"

    # Restart server and verify conversation history, session memory, and SHA-256 report survive
    with server(profile, tmp_path / "pg2.log") as port:
        client = AgentOSClient.from_local_profile(profile, port=port)
        detail = client.get_playground_session(session.id)
        assert len(detail.turns) == 2
        assert detail.session_state_revision >= 2
        assert detail.session_state.get("cursor") == "turn-2"

        report = client.export_playground_report(session.id)
        assert len(report.sha256) == 64
        assert report.total_turns == 2
        assert report.total_input_tokens == 0 and report.total_output_tokens == 0
        assert report.execution_modes_used == ["offline_demo"]


def test_playground_live_sse_streaming_with_local_model_gateway(tmp_path: Path) -> None:
    srv, bport = _streaming_mock_server()
    profile = tmp_path / "pg_stream_gw"
    try:
        assert cli("init", "--data-dir", str(profile)).returncode == 0
        (profile / "gateway.json").write_text(
            json.dumps(
                {
                    "providers": {
                        "local_stream": {
                            "family": "llama_cpp",
                            "model": "qwen2.5-stream",
                            "endpoint": f"http://127.0.0.1:{bport}/v1/chat/completions",
                            "context_tokens": 8192,
                            "tier": "local",
                            "quality_tier": "standard",
                            "streaming": True,
                            "price": {"version": "zero", "input_nanos": 0, "output_nanos": 0},
                        }
                    },
                    "routes": {
                        "local-chat": {
                            "classification": "local",
                            "default_mode": "local_only",
                            "candidates": ["local_stream"],
                        }
                    },
                    "max_calls": 20,
                    "max_tokens": 100000,
                    "max_cost_nanos": 0,
                }
            ),
            encoding="utf-8",
        )

        with server(profile, tmp_path / "gw_stream.log", "--enable-gateway") as port:
            client = AgentOSClient.from_local_profile(profile, port=port)
            spec = AgentSpec.model_validate_json(
                json.dumps(
                    {
                        "schema_version": 1,
                        "name": "Local Streaming Agent",
                        "role": "Streaming assistant",
                        "instructions": "Answer concisely.",
                        "execution_mode": "model_gateway",
                        "model_route": "local-chat",
                        "routing_mode": "local_only",
                        "budget": {
                            "max_tokens_per_run": 1024,
                            "max_cost_nanos_per_run": 0,
                            "max_tool_calls": 0,
                            "max_steps": 1,
                        },
                    }
                )
            )
            rev = client.publish_agent("local-streamer", spec)
            sess = client.create_playground_session(
                PlaygroundSessionCreate(agent_id="local-streamer", agent_revision=rev.revision)
            )

            events = list(
                client.stream_playground_turn(
                    sess.id, PlaygroundTurnRequest(message="Say hello via streaming.")
                )
            )
            deltas = [ev.text for ev in events if ev.type == "delta" and ev.text]
            assert "".join(deltas) == "Streamed verified reply."
            assert len(deltas) == 2
            final_ev = events[-1]
            assert final_ev.type == "completed" and final_ev.turn is not None
            assert final_ev.turn.execution_mode == "model_gateway"
            assert final_ev.turn.provider == "local_stream"
            assert final_ev.turn.input_tokens == 31 and final_ev.turn.output_tokens == 12
            assert final_ev.turn.charged_nanos == 0 and final_ev.turn.cost_usd == "0.000000000"

            report = client.export_playground_report(sess.id)
            assert report.total_input_tokens == 31 and report.total_output_tokens == 12
            assert report.execution_modes_used == ["model_gateway"]
    finally:
        srv.shutdown()
        srv.server_close()
