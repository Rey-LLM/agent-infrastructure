"""Free & Budget AI Gateway tests: routing modes, discovery, rate limits, analytics, workflows."""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from agentos.client import AgentOSClient
from agentos.models import ModelRequest
from agentos_server.database import workspaces
from agentos_server.providers.config import GatewayConfig, Provider, ProviderError
from agentos_server.providers.gateway import ModelGateway
from agentos_server.providers.ledger import gateway_analytics
from pydantic import ValidationError
from test_local_foundation import cli, server
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine

pytestmark = pytest.mark.providers


def _chat_ok(
    content: str, prompt_tokens: int = 12, completion_tokens: int = 8
) -> dict[str, object]:
    return {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _multi_tier_config(
    local_port: int = 18080,
    *,
    max_cost_nanos: int | None = 500_000_000,
) -> GatewayConfig:
    return GatewayConfig.model_validate_json(
        json.dumps(
            {
                "providers": {
                    "unpriced_local": {
                        "family": "compatible",
                        "model": "mystery-local",
                        "endpoint": f"http://127.0.0.1:{local_port}/v1/chat/completions",
                        "context_tokens": 4096,
                        "tier": "local",
                        "quality_tier": "standard",
                        "structured": True,
                        "tools": True,
                        "price": None,
                    },
                    "paid_premium": {
                        "family": "openai",
                        "model": "gpt-4.1",
                        "secret_env": "AGENTOS_KEY_PAID_PREMIUM",
                        "context_tokens": 32768,
                        "tier": "premium",
                        "quality_tier": "high",
                        "structured": True,
                        "tools": True,
                        "price": {"version": "paid-v1", "input_nanos": 5000, "output_nanos": 15000},
                    },
                    "budget_cloud": {
                        "family": "compatible",
                        "model": "budget-mini",
                        "endpoint": "https://budget.example.org/v1/chat/completions",
                        "secret_env": "AGENTOS_KEY_BUDGET_CLOUD",
                        "context_tokens": 16384,
                        "tier": "budget",
                        "quality_tier": "standard",
                        "structured": True,
                        "tools": True,
                        "price": {"version": "budget-v1", "input_nanos": 200, "output_nanos": 400},
                    },
                    "free_cloud": {
                        "family": "compatible",
                        "model": "llama-3.3-70b:free",
                        "endpoint": "https://free.example.org/v1/chat/completions",
                        "secret_env": "AGENTOS_KEY_FREE_CLOUD",
                        "context_tokens": 32768,
                        "tier": "free",
                        "quality_tier": "standard",
                        "rpm_limit": 2,
                        "structured": True,
                        "tools": True,
                        "price": {"version": "free-v1", "input_nanos": 0, "output_nanos": 0},
                    },
                    "local_llama": {
                        "family": "llama_cpp",
                        "model": "qwen2.5-local",
                        "endpoint": f"http://127.0.0.1:{local_port}/v1/chat/completions",
                        "context_tokens": 8192,
                        "tier": "local",
                        "quality_tier": "economy",
                        "structured": True,
                        "tools": True,
                        "price": {"version": "local-zero", "input_nanos": 0, "output_nanos": 0},
                    },
                },
                "routes": {
                    "mixed": {
                        "classification": "public",
                        "default_mode": "configured",
                        "candidates": [
                            "unpriced_local",
                            "paid_premium",
                            "budget_cloud",
                            "free_cloud",
                            "local_llama",
                        ],
                    },
                    "unpriced_only": {
                        "classification": "local",
                        "default_mode": "free_only",
                        "candidates": ["unpriced_local"],
                    },
                },
                "max_calls": 50,
                "max_tokens": 500_000,
                "max_cost_nanos": max_cost_nanos,
            }
        )
    )


@pytest_asyncio.fixture
async def workspace(engine):
    tenant = uuid4().hex
    async with engine.begin() as db:
        await db.execute(workspaces.insert().values(id=tenant, name="GatewayTest"))
    return tenant


def test_provider_validation_invariants():
    # llama_cpp must stay loopback-only like ollama.
    with pytest.raises(ValidationError):
        Provider(
            family="llama_cpp",
            model="local-gguf",
            endpoint="https://remote.example.org/v1/chat/completions",
            secret_env="AGENTOS_KEY_BAD",
            context_tokens=4096,
        )
    # Free tier cannot declare nonzero pricing.
    with pytest.raises(ValidationError):
        Provider(
            family="compatible",
            model="not-free",
            endpoint="https://api.example.org/v1/chat/completions",
            secret_env="AGENTOS_KEY_BAD2",
            context_tokens=4096,
            tier="free",
            price={"version": "v1", "input_nanos": 1, "output_nanos": 0},
        )
    # Unknown pricing (price=None) is NEVER free, even on local loopback.
    unpriced = Provider(
        family="llama_cpp",
        model="local-gguf",
        context_tokens=4096,
        price=None,
    )
    assert unpriced.local is True
    assert unpriced.is_free is False


@pytest.mark.asyncio
async def test_routing_modes_and_unknown_pricing_never_free(engine, workspace):
    seen: list[str] = []

    async def transport(provider: Provider, *args):
        seen.append(provider.model)
        if provider.family == "openai":
            yield {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": f"from:{provider.model}"}],
                    }
                ],
                "usage": {"input_tokens": 12, "output_tokens": 8},
            }
            return
        yield _chat_ok(f"from:{provider.model}")

    gateway = ModelGateway(engine, _multi_tier_config(), transport)

    # 1. Unknown pricing MUST be rejected in free_only mode (never treated as free).
    unpriced_req = ModelRequest(route="unpriced_only", classification="local", prompt="hello")
    explanation = gateway.explain(unpriced_req)
    assert explanation.selected_provider is None
    assert explanation.decisions[0].reason == "unpriced_not_free"
    with pytest.raises(ProviderError, match="unpriced_not_free"):
        await gateway.generate(workspace, unpriced_req, uuid4().hex)

    # 2. free_only mode skips unpriced and paid providers, preferring local zero-cost first.
    free_req = ModelRequest(
        route="mixed", classification="public", prompt="hello", routing_mode="free_only"
    )
    free_plan = gateway.explain(free_req)
    assert free_plan.selected_provider == "local_llama"
    reasons = {d.provider: (d.status, d.reason) for d in free_plan.decisions}
    assert reasons["unpriced_local"] == ("skipped", "unpriced_not_free")
    assert reasons["paid_premium"] == ("skipped", "paid_denied_in_free_mode")
    assert reasons["budget_cloud"] == ("skipped", "paid_denied_in_free_mode")
    assert reasons["free_cloud"] == ("fallback_eligible", "fallback_ready")
    assert reasons["local_llama"] == ("selected", "selected")
    res = await gateway.generate(workspace, free_req, uuid4().hex)
    assert res.provider == "local_llama"
    assert res.routing is not None and res.routing.effective_mode == "free_only"

    # 3. local_only mode rejects all remote/cloud candidates.
    local_req = ModelRequest(
        route="mixed", classification="public", prompt="hello", routing_mode="local_only"
    )
    local_plan = gateway.explain(local_req)
    assert local_plan.selected_provider == "local_llama"
    assert (await gateway.generate(workspace, local_req, uuid4().hex)).provider == "local_llama"
    local_reasons = {d.provider: d.reason for d in local_plan.decisions}
    assert local_reasons["unpriced_local"] == "unpriced_route"
    assert local_reasons["paid_premium"] == "non_local_denied"
    assert local_reasons["free_cloud"] == "non_local_denied"
    assert local_reasons["budget_cloud"] == "non_local_denied"

    # 4. budget_controlled mode rejects unpriced candidates and selects lowest cost.
    budget_req = ModelRequest(
        route="mixed",
        classification="public",
        prompt="hello",
        routing_mode="budget_controlled",
        max_cost_nanos=150_000,
    )
    budget_plan = gateway.explain(budget_req)
    assert budget_plan.selected_provider == "local_llama"
    budget_reasons = {d.provider: d.reason for d in budget_plan.decisions}
    assert budget_reasons["unpriced_local"] == "unpriced_route"
    assert budget_reasons["paid_premium"] == "request_budget_exceeded"

    # 5. quality_first mode selects highest quality tier (high > standard > economy).
    quality_req = ModelRequest(
        route="mixed", classification="public", prompt="hello", routing_mode="quality_first"
    )
    quality_plan = gateway.explain(quality_req)
    assert quality_plan.selected_provider == "paid_premium"
    res_q = await gateway.generate(workspace, quality_req, uuid4().hex)
    assert res_q.provider == "paid_premium"

    # The full-window hold cannot fit even an unused workspace. Skip that
    # candidate before sorting in both the dry run and the live dispatch.
    tight = _multi_tier_config(max_cost_nanos=50_000_000)
    tight_gateway = ModelGateway(engine, tight, transport)
    tight_plan = tight_gateway.explain(quality_req)
    assert tight_plan.selected_provider == "free_cloud"
    reasons = {d.provider: d.reason for d in tight_plan.decisions}
    assert reasons["paid_premium"] == "workspace_budget_exceeded"
    assert (
        await tight_gateway.generate(workspace, quality_req, uuid4().hex)
    ).provider == "free_cloud"

    zero = ModelGateway(engine, _multi_tier_config(max_cost_nanos=0), transport)
    zero_plan = zero.explain(quality_req)
    assert zero_plan.selected_provider == "free_cloud"
    assert all(d.is_free for d in zero_plan.decisions if d.status != "skipped")

    paid_only = tight.model_dump(mode="json")
    paid_only["routes"]["mixed"]["candidates"] = ["paid_premium"]
    denied = ModelGateway(
        engine, GatewayConfig.model_validate_json(json.dumps(paid_only)), transport
    )
    with pytest.raises(ProviderError, match="budget_exhausted"):
        await denied.generate(workspace, quality_req, uuid4().hex)

    assert seen == ["qwen2.5-local", "qwen2.5-local", "gpt-4.1", "llama-3.3-70b:free"]


@pytest.mark.asyncio
async def test_rpm_limit_and_retry_after_fallback_with_analytics(engine, workspace):
    calls: list[str] = []

    async def transport(provider: Provider, *args):
        calls.append(provider.model)
        if provider.model == "qwen2.5-local":
            raise ProviderError(
                "rate_limited", retryable=True, rejected=True, retry_after_seconds=45
            )
        yield _chat_ok("fallback-ok", prompt_tokens=10, completion_tokens=5)

    gateway = ModelGateway(engine, _multi_tier_config(), transport)
    req = ModelRequest(
        route="mixed", classification="public", prompt="check", routing_mode="free_only"
    )

    # First call hits local_llama (429 Retry-After: 45) -> falls back to free_cloud.
    first = await gateway.generate(workspace, req, uuid4().hex)
    assert first.provider == "free_cloud"
    assert first.routing is not None
    assert [d.status for d in first.routing.decisions if d.provider == "local_llama"] == [
        "attempted_failed"
    ]
    assert [d.reason for d in first.routing.decisions if d.provider == "free_cloud"] == [
        "fallback_selected"
    ]

    # Health monitor reports rate_limited cooldown on local_llama.
    health = {h.provider: h for h in gateway.health_snapshot()}
    assert health["local_llama"].status == "rate_limited"
    assert health["local_llama"].rate_limit_hits == 1
    assert health["local_llama"].cooldown_remaining_seconds > 0
    assert health["free_cloud"].recent_rpm == 1

    # Second call skips local_llama immediately (cooldown) and uses free_cloud (rpm_limit=2).
    second = await gateway.generate(workspace, req, uuid4().hex)
    assert second.provider == "free_cloud"
    assert calls == ["qwen2.5-local", "llama-3.3-70b:free", "llama-3.3-70b:free"]

    # Third call hits free_cloud rpm_limit=2 proactively without dispatching!
    with pytest.raises(ProviderError, match="rate_limited"):
        await gateway.generate(workspace, req, uuid4().hex)
    assert len(calls) == 3

    # Analytics in SQL report exact requests, fallback count, rate limits, and zero cost.
    async with engine.connect() as db:
        stats = await gateway_analytics(db, workspace)
    assert stats.total_requests == 2
    assert stats.fallback_requests == 1
    assert stats.total_attempts == 3
    assert stats.settled_attempts == 2
    assert stats.failed_attempts == 1
    assert stats.rate_limited_attempts == 1
    assert stats.total_tokens == 30
    assert stats.charged_nanos == 0
    assert stats.cost_usd == "0.000000000"
    assert len(stats.by_provider) == 2
    assert stats.by_route[0].route == "mixed" and stats.by_route[0].fallback_requests == 1


def test_http_discovery_presets_explain_and_workflow_gateway_integration(tmp_path: Path):
    seen_calls: list[tuple[str, str]] = []

    class LocalBackendHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
            elif self.path == "/v1/models":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(
                    json.dumps(
                        {"object": "list", "data": [{"id": "qwen2.5-gguf"}, {"id": "other-gguf"}]}
                    ).encode()
                )
            elif self.path == "/api/tags":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"models": [{"name": "llama3.2:latest"}]}).encode())
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen_calls.append((self.path, body["model"]))
            if self.path == "/api/chat":
                # Simulate rate limit with Retry-After on Ollama primary so workflow falls back.
                self.send_response(429)
                self.send_header("Retry-After", "30")
                self.end_headers()
                return
            # llama_cpp structured output response for workflow checklist evaluation.
            prompt_payload = json.loads(body["messages"][0]["content"])
            notes = prompt_payload["untrusted_memory"][0]["content"].casefold()
            legend = prompt_payload["term_legend"]
            answer = {key: term.casefold() in notes for key, term in legend.items()}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(_chat_ok(json.dumps(answer), 25, 10)).encode())

    profile = tmp_path / "gw_workflow"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    token = (profile / "local.token").read_text(encoding="ascii").strip()

    with ThreadingHTTPServer(("127.0.0.1", 0), LocalBackendHandler) as backend:
        thread = threading.Thread(target=backend.serve_forever, daemon=True)
        thread.start()
        try:
            bport = backend.server_port
            gw_cfg = {
                "providers": {
                    "ollama_primary": {
                        "family": "ollama",
                        "model": "llama3.2",
                        "endpoint": f"http://127.0.0.1:{bport}/api/chat",
                        "context_tokens": 8192,
                        "tier": "local",
                        "quality_tier": "high",
                        "structured": True,
                        "price": {"version": "local-zero", "input_nanos": 0, "output_nanos": 0},
                    },
                    "llama_fallback": {
                        "family": "llama_cpp",
                        "model": "qwen2.5-gguf",
                        "endpoint": f"http://127.0.0.1:{bport}/v1/chat/completions",
                        "context_tokens": 8192,
                        "tier": "local",
                        "quality_tier": "standard",
                        "structured": True,
                        "price": {"version": "local-zero", "input_nanos": 0, "output_nanos": 0},
                    },
                    "remote_paid": {
                        "family": "openai",
                        "model": "gpt-4.1",
                        "secret_env": "AGENTOS_KEY_REMOTE_NEVER_CALLED",
                        "context_tokens": 32768,
                        "tier": "premium",
                        "quality_tier": "high",
                        "structured": True,
                        "price": {"version": "paid", "input_nanos": 5000, "output_nanos": 15000},
                    },
                },
                "routes": {
                    "free-review": {
                        "classification": "local",
                        "default_mode": "free_only",
                        "candidates": ["ollama_primary", "llama_fallback"],
                    },
                    "hybrid": {
                        "classification": "public",
                        "default_mode": "budget_controlled",
                        "candidates": ["remote_paid", "llama_fallback"],
                    },
                },
                "max_calls": 20,
                "max_tokens": 100_000,
                "max_cost_nanos": 0,
            }
            cfg_path = profile / "gateway.json"
            cfg_path.write_text(json.dumps(gw_cfg), encoding="utf-8")
            if os.name != "nt":
                cfg_path.chmod(0o600)

            with server(profile, tmp_path / "srv.log", "--enable-gateway") as port:
                base = f"http://127.0.0.1:{port}"
                client = AgentOSClient(base, token=token)

                # Presets endpoint returns local + free-tier templates without secrets.
                presets = client.model_presets()
                preset_ids = {p.id for p in presets}
                assert {"ollama-local", "llama-cpp-local", "openrouter-free", "groq-free"} <= (
                    preset_ids
                )

                # Loopback capability discovery probes local Ollama & llama.cpp, skips remote.
                discovered = {d.provider: d for d in client.model_discover()}
                assert discovered["ollama_primary"].status == "ok"
                assert discovered["ollama_primary"].configured_model_available is True
                assert discovered["llama_fallback"].status == "ok"
                assert discovered["llama_fallback"].configured_model_available is True
                assert discovered["remote_paid"].status == "skipped_remote"
                assert discovered["remote_paid"].reachable is False

                # Dry-run explain shows budget_controlled chooses free llama_fallback over paid.
                exp = client.model_explain(
                    ModelRequest(
                        route="hybrid",
                        classification="public",
                        prompt="Check release notes",
                        routing_mode="budget_controlled",
                    )
                )
                assert exp.selected_provider == "llama_fallback"

                # Workflow validation rejects routing_mode without model_route.
                bad_spec = {
                    "schema_version": 1,
                    "max_model_calls": 1,
                    "output": "agent1",
                    "nodes": [
                        {
                            "kind": "fixture_agent",
                            "id": "agent1",
                            "required_terms": ["migration"],
                            "routing_mode": "free_only",
                        }
                    ],
                }
                with pytest.raises(Exception, match="invalid_model_route"):
                    client.validate_workflow("bad-gw", bad_spec)

                # Publish & run a workflow step backed by the Free & Budget Model Gateway!
                gw_workflow = {
                    "schema_version": 1,
                    "max_model_calls": 1,
                    "output": "gw-reviewer",
                    "nodes": [
                        {
                            "kind": "fixture_agent",
                            "id": "gw-reviewer",
                            "required_terms": ["migration", "rollback"],
                            "model_route": "free-review",
                            "routing_mode": "free_only",
                        }
                    ],
                }
                rev = client.publish_workflow("gw-review", gw_workflow)
                run = client.submit_run("gw-review", rev.revision)
                done = client.wait_for_run(run.id, timeout=15.0)
                assert done.status == "succeeded"
                assert done.result is not None
                findings = {f.term: f.present for f in done.result.findings}
                assert findings == {"migration": True, "rollback": False}

                # Trace span recorded gateway fallback & provider metadata.
                spans = client.list_traces(run_id=done.id)
                gw_spans = [s for s in spans if s.name == "gateway:free-review"]
                assert len(gw_spans) == 1
                assert gw_spans[0].attributes["provider"] == "llama_fallback"
                assert gw_spans[0].attributes["fallback_used"] is True
                assert gw_spans[0].attributes["routing_mode"] == "free_only"

                # Health, analytics, and CLI parity all reflect the fallback run.
                health = {h.provider: h for h in client.model_health()}
                assert health["ollama_primary"].status == "rate_limited"
                analytics = client.model_analytics()
                assert analytics.total_requests == 1 and analytics.fallback_requests == 1
                assert analytics.charged_nanos == 0

                # Offline replay marks gateway-backed step incomplete without calling providers.
                calls_before_replay = len(seen_calls)
                replay = client.replay_run(done.id)
                assert replay.comparison == "incomplete"
                assert replay.diffs[0].reason == "uncaptured_model_output"
                assert len(seen_calls) == calls_before_replay

                # Private memory on a workflow node MUST NOT egress to a public gateway route.
                mem_leak_wf = {
                    "schema_version": 1,
                    "max_model_calls": 1,
                    "output": "leak-attempt",
                    "nodes": [
                        {
                            "kind": "fixture_agent",
                            "id": "leak-attempt",
                            "memory_query": "rollback",
                            "required_terms": ["migration"],
                            "model_route": "hybrid",
                            "routing_mode": "budget_controlled",
                        }
                    ],
                }
                mem_leak_wf["max_tool_calls"] = 1
                mem_leak_wf["nodes"][0]["tools"] = ["read_notes"]
                leak_rev = client.publish_workflow("mem-public-blocked", mem_leak_wf)
                leak_run = client.submit_run("mem-public-blocked", leak_rev.revision)
                leak_done = client.wait_for_run(leak_run.id, timeout=15.0)
                assert leak_done.status == "failed"
                assert leak_done.error_code == "model_egress_denied"
                # The scheduler records a fenced hold before execution, even on denial.
                (operation,) = client.get_run_tools(leak_run.id)
                assert operation.dispatched_at is None
                assert operation.reason == "attempt_stopped"

                # CLI subcommands work cleanly.
                conn = ["--url", base, "--data-dir", str(profile)]
                local = cli("models", "discover", "--require-local", *conn)
                assert local.returncode == 0 and json.loads(local.stdout)
                cli_presets = cli("models", "presets", *conn)
                assert cli_presets.returncode == 0
                assert "llama-cpp-local" in cli_presets.stdout
                cli_explain = cli("models", "explain", "free-review", "--mode", "free_only", *conn)
                assert cli_explain.returncode == 0
                assert json.loads(cli_explain.stdout)["selected_provider"] == "llama_fallback"
                cli_analytics = cli("models", "analytics", *conn)
                assert cli_analytics.returncode == 0
                assert json.loads(cli_analytics.stdout)["fallback_requests"] == 1

            # Without --enable-gateway, a workflow referencing model_route fails closed.
            with server(profile, tmp_path / "srv_nogw.log") as port_nogw:
                client_nogw = AgentOSClient(f"http://127.0.0.1:{port_nogw}", token=token)
                run_fail = client_nogw.submit_run("gw-review", rev.revision)
                done_fail = client_nogw.wait_for_run(run_fail.id, timeout=15.0)
                assert done_fail.status == "failed"
                assert done_fail.error_code == "gateway_unavailable"
        finally:
            backend.shutdown()
            thread.join()


def test_offline_gateway_doctor_keeps_configuration_private(tmp_path):
    profile = tmp_path / "profile"
    args = ("--data-dir", str(profile))
    assert cli("init", *args).returncode == 0
    check = ("doctor", "--gateway", *args)
    missing = cli(*check)
    assert missing.returncode and "gateway.example.json" in missing.stderr
    path = profile / "gateway.json"
    config = _multi_tier_config().model_dump(mode="json")
    config["providers"]["paid_premium"]["context_tokens"] = "hidden-input"
    path.write_text(json.dumps(config))
    if os.name != "nt":
        path.chmod(0o600)
    invalid = cli(*check)
    assert invalid.returncode and "providers.*.context_tokens" in invalid.stderr
    assert "hidden-input" not in invalid.stderr and "AGENTOS_KEY_" not in invalid.stderr
    path.write_text(_multi_tier_config().model_dump_json())
    ready = cli(*check, "--json")
    assert ready.returncode == 0 and "AGENTOS_KEY_" not in ready.stdout
    assert json.loads(ready.stdout)["gateway"] == {
        "providers": 5,
        "routes": 2,
        "local_providers": 2,
        "cost_capped": True,
    }


@pytest.mark.asyncio
async def test_discovery_prefix_malformed_and_large_catalog():
    from agentos_server.providers.transport import discover_local_provider

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            payload = {
                "/local/v1/models": {
                    "data": [{"id": str(i)} for i in range(105)] + [{"id": "selected"}]
                },
                "/api/tags": {"models": [{"model": "host:1234/m:latest"}]},
                "/v1/models": {"error": "unexpected payload"},
            }[self.path]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as backend:
        thread = threading.Thread(target=backend.serve_forever, daemon=True)
        thread.start()
        try:
            root = f"http://127.0.0.1:{backend.server_port}"

            async def discover(endpoint, model="selected", family="compatible"):
                return await discover_local_provider(
                    "test",
                    Provider(
                        family=family,
                        endpoint=root + endpoint,
                        model=model,
                        context_tokens=4096,
                    ),
                )

            result = await discover("/local/v1/chat/completions")
            assert result.configured_model_available and len(result.discovered_models) == 100
            bad = await discover("/v1/chat/completions")
            assert bad.status == "malformed" and bad.configured_model_available is None
            tag = await discover("/api/chat", "host:1234/m", "ollama")
            assert tag.configured_model_available
        finally:
            backend.shutdown()
            thread.join()
