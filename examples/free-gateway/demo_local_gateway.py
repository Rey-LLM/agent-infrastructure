"""Self-contained zero-credit demo of the AgentOS Free & Budget AI Gateway.

Starts a temporary loopback mock Ollama + llama.cpp server and a disposable AgentOS
server with --enable-gateway, demonstrating:
  1. Provider presets & safe loopback capability discovery (remote providers skipped).
  2. Transparent dry-run routing explanations across free_only, local_only,
     budget_controlled, and quality_first modes (proving unknown pricing is never free).
  3. Preflight token estimation and JSON compaction hints.
  4. A real workflow run hitting HTTP 429 Retry-After on Ollama and falling back
     automatically to local llama.cpp with $0 cost, trace span recording, SQL analytics,
     and safe offline replay.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agentos import AgentOSClient
from agentos.models import ModelRequest, TokenEstimateRequest


def _start_mock_local_models() -> tuple[ThreadingHTTPServer, threading.Thread]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path == "/health":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
            elif self.path == "/api/tags":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"models": [{"name": "llama3.2:latest"}]}).encode())
            elif self.path == "/v1/models":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(
                    json.dumps({"object": "list", "data": [{"id": "qwen2.5-local-gguf"}]}).encode()
                )
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            body = json.loads(raw)
            if self.path == "/api/chat":
                # Simulate rate limit with Retry-After so AgentOS falls back automatically.
                self.send_response(429)
                self.send_header("Retry-After", "30")
                self.end_headers()
                return
            payload = json.loads(body["messages"][0]["content"])
            notes = payload["untrusted_memory"][0]["content"].casefold()
            legend = payload["term_legend"]
            answer = {key: term.casefold() in notes for key, term in legend.items()}
            reply = {
                "choices": [{"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 24, "completion_tokens": 9, "total_tokens": 33},
            }
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(reply).encode())

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    return httpd, worker


def _wait_ready(port: int) -> None:
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health/ready", timeout=1) as resp:
                if resp.status == 200:
                    return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("AgentOS local server did not become ready in time")


def main() -> int:
    httpd, thread = _start_mock_local_models()
    tmp = Path(tempfile.mkdtemp(prefix="agentos-free-gw-demo-"))
    profile = tmp / "profile"
    server_proc: subprocess.Popen[str] | None = None
    try:
        bport = httpd.server_port
        agentos_bin = str(
            Path(sys.executable).with_name("agentos" + (".exe" if os.name == "nt" else ""))
        )
        if not Path(agentos_bin).is_file():
            agentos_bin = "agentos"

        subprocess.run([agentos_bin, "init", "--data-dir", str(profile)], check=True)
        gw_cfg = {
            "providers": {
                "unpriced_local": {
                    "family": "compatible",
                    "model": "mystery-model",
                    "endpoint": f"http://127.0.0.1:{bport}/v1/chat/completions",
                    "context_tokens": 4096,
                    "tier": "local",
                    "structured": True,
                    "price": None,
                },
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
                "llama_cpp_fallback": {
                    "family": "llama_cpp",
                    "model": "qwen2.5-local-gguf",
                    "endpoint": f"http://127.0.0.1:{bport}/v1/chat/completions",
                    "context_tokens": 8192,
                    "tier": "local",
                    "quality_tier": "standard",
                    "structured": True,
                    "price": {"version": "local-zero", "input_nanos": 0, "output_nanos": 0},
                },
                "paid_cloud": {
                    "family": "openai",
                    "model": "gpt-4.1",
                    "secret_env": "AGENTOS_KEY_DEMO_UNUSED",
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
                    "candidates": ["unpriced_local", "ollama_primary", "llama_cpp_fallback"],
                },
                "hybrid": {
                    "classification": "public",
                    "default_mode": "free_only",
                    "candidates": [
                        "unpriced_local",
                        "paid_cloud",
                        "ollama_primary",
                        "llama_cpp_fallback",
                    ],
                },
            },
            "max_calls": 20,
            "max_tokens": 200_000,
            "max_cost_nanos": 0,
        }
        cfg_file = profile / "gateway.json"
        cfg_file.write_text(json.dumps(gw_cfg, indent=2), encoding="utf-8")
        if os.name != "nt":
            cfg_file.chmod(0o600)

        server_proc = subprocess.Popen(
            [
                agentos_bin,
                "serve",
                "--data-dir",
                str(profile),
                "--enable-gateway",
                "--port",
                "0",
            ],
            stderr=subprocess.PIPE,
            text=True,
        )
        assert server_proc.stderr is not None
        port: int | None = None
        for line in server_proc.stderr:
            if '"server_starting"' in line:
                port = int(json.loads(line)["port"])
                break
        if port is None:
            raise RuntimeError("Could not detect AgentOS listening port")
        _wait_ready(port)

        with AgentOSClient.from_local_profile(profile, port=port) as client:
            print(f"1. Curated provider presets: {len(client.model_presets())} templates")

            discovered = client.model_discover()
            print("2. Loopback discovery:")
            for item in discovered:
                print(
                    f"   - {item.provider} ({item.family}): status={item.status}, "
                    f"models={list(item.discovered_models)}"
                )

            print("3. Dry-run routing explanations (0 API calls, 0 cost):")
            for mode in ("free_only", "local_only", "budget_controlled", "quality_first"):
                exp = client.model_explain(
                    ModelRequest(
                        route="hybrid",
                        classification="public",
                        prompt="Review migration notes",
                        routing_mode=mode,
                    )
                )
                skipped = {d.provider: d.reason for d in exp.decisions if d.status == "skipped"}
                print(f"   - {mode:18s} -> selected={exp.selected_provider} | skipped={skipped}")

            est = client.estimate_tokens(
                TokenEstimateRequest(
                    prompt=json.dumps({"task": "review", "terms": ["migration"]}, indent=4),
                    route="free-review",
                )
            )
            print(
                f"4. Token preflight: conservative={est.conservative_input_tokens}, "
                f"savings_bytes={est.potential_savings_bytes}, hint={est.hints[0]}"
            )

            wf_spec = json.loads(
                Path(__file__).with_name("workflow.json").read_text(encoding="utf-8")
            )
            rev = client.publish_workflow("free-gateway-demo", wf_spec)
            run = client.submit_run("free-gateway-demo", rev.revision)
            done = client.wait_for_run(run.id, timeout=15.0)
            print(f"5. Workflow run {done.id[:8]} finished: status={done.status}")
            assert done.status == "succeeded" and done.result is not None
            print(
                "   Findings:",
                {f.term: f.present for f in done.result.findings},
            )

            analytics = client.model_analytics()
            print(
                f"6. SQL Gateway Analytics: requests={analytics.total_requests}, "
                f"fallbacks={analytics.fallback_requests}, "
                f"rate_limited={analytics.rate_limited_attempts}, cost_usd=${analytics.cost_usd}"
            )
            replay = client.replay_run(done.id)
            print(
                f"7. Offline replay: comparison={replay.comparison} "
                f"(reason={replay.diffs[0].reason}, zero outbound provider calls)"
            )
        return 0
    finally:
        if server_proc is not None and server_proc.poll() is None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server_proc.kill()
        httpd.shutdown()
        thread.join(timeout=2)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
