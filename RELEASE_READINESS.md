# AgentOS v0.2.0-beta.1 Release Readiness Report

## Decision on 17 December 2026

**Ready for public beta pre-release (`v0.2.0-beta.1` / `0.2.0b1`) for developer evaluation.** Stable production GA approval remains open pending the remaining gates below. This pre-release advances Alembic head to **`0012_agent_studio_teams_arena`** and synchronizes `agentos-client` and `agentos-server` to `0.2.0b1`. See [v0.2.0-beta.1 release notes](docs/releases/v0.2.0-beta.1.md), [audit reconciliation](AUDIT_REPORT.md), and [development status](DEVELOPMENT_STATUS.md).

### What ran

| Check | Evidence and scope |
| --- | --- |
| Windows x64, SQLite (`0012_agent_studio_teams_arena`) | **199 passed**, 55 deselected locally on Python 3.12.16. Covers Phases 1–13 plus Agent Studio, Playground SSE streaming/approvals/reports, Multi-Agent Teams (6 patterns, anti-loop, isolation, recovery), 8 Agent Templates, Model Arena (paid blocking, JSON/tools/evals), Hosted JWT RBAC + cross-workspace isolation, and POSIX `0o600` config permission regression. |
| GitHub Actions CI (`4793faf`) | [Run `50052668154`](https://github.com/Rey-LLM/agent-infrastructure/actions/runs/50052668154) passed all **6/6 required jobs**: Ubuntu & Windows Python 3.12.16 / 3.13.18 offline test suites, fixed Linux bubblewrap isolation + timeout PID-namespace descendant cleanup probe, disposable Ubuntu PostgreSQL 17 service lane (including `0012` Studio/Teams tenant isolation), and Ubuntu Docker Compose build/migration/auth/restart check. |
| Static checks & typing | `ruff check .`, `ruff format --check .` (145 files), `mypy packages` (69 source files), `node --check`, `git diff --check`, `uv lock --check`, and secret scan all exited 0. |
| Chrome 159 (Playwright 1.66.0) | **3 of 3 Playwright journeys passed** across all 13 UI views (`1280px`, `768px`, `390px`) with zero page errors, zero external requests, zero horizontal overflow, and visually inspected captures in `docs/images/`. |
| Authentication & RBAC | Local unauthenticated requests return 401. Hosted JWT and role checks (`viewer` denied 403 on Studio/Templates/Arena/Playground approvals), cross-workspace 404 isolation (including cross-workspace team agent references), and MCP manifest digest pins verified. |
| Local inference | The installed 24B model served through LM Studio passed strict discovery and completed [the workflow](examples/free-gateway/workflow.json) with both expected terms, one call, 344 tokens and zero configured cost; restart preserved checkpoint and rejected a second call with `429 budget_exhausted`. |
| Build and distribution (`0.2.0b1`) | Both `0.2.0b1` wheels (`agentos-client` sole dependency: `pydantic`) and sdists plus locked `constraints.txt` built offline and passed fresh isolated venv install, `uv pip check`, `agentos --version`, `init`, `doctor`, and `demo`. |

The [RC2 Actions run](https://github.com/Rey-LLM/agent-infrastructure/actions/runs/49785290128) targets application commit `1538ff6`. Local tests additionally cover Qdrant, Chrome and a loopback model. CI does not require a paid model credential.

## Requirement-by-requirement verification matrix

| Area / Requirement | Implementation | Verified Status | Evidence |
| --- | --- | --- | --- |
| **Phase 1: Local-first foundation & HTTP boundary** | Loopback-only listener, owner-only ACLs, private SQLite WAL, Alembic migrations (`0001`–`0011`), RFC 9457 errors, Host/Origin/proxy guards | Verified | `test_local_foundation.py`, `test_postgres_foundation.py` |
| **Phase 2: Orchestration & durable DAG scheduler** | Bounded JSON/YAML workflow compiler, immutable scoped revisions, per-node leases/fences, conditional branches, collect/fail-fast joins, retries, worker crash recovery | Verified (SQLite + PG17) | `test_workflow_http.py`, `test_fixture_runs.py`, `test_scheduler.py` |
| **Phase 3: Free & Budget Model Gateway & budget accounting** | Opt-in `--enable-gateway`, 6 wire families (OpenAI, Anthropic, Gemini, Ollama, `llama_cpp`, Compatible), routing modes (`configured`, `free_only`, `local_only`, `budget_controlled`, `quality_first`), unknown pricing never treated as free, bounded `Retry-After` plus per-process RPM and TPM limits, loopback-only capability discovery, dry-run routing explanations, SQL cost/usage analytics, curated presets, token preflight estimator, and opt-in workflow `model_route` integration with private-memory egress protection | Local model, HTTP fixtures and PG17 tested. Remote billing unverified. | `test_providers.py`, `test_free_budget_gateway.py` |
| **Phase 4: Private memory, session state & Qdrant** | Actor-scoped SQL memory with TTL/revocation, optimistic session revisions + history, lexical retrieval, optional Qdrant vector projection with live SQL re-check & outage fallback | Verified (SQLite + PG17 + live Qdrant) | `test_memory.py` (including real Qdrant outage/restart/reindex tests) |
| **Phase 5: Tool broker, trusted plugins & MCP** | Fenced broker receipts, idempotent markers, explicitly activated plugins, official `mcp` SDK client & server (stdio + authenticated loopback Streamable HTTP `/mcp`), 8 read-only MCP tools, 3 MCP resources, 1 MCP prompt, JSON Schema validation, schema drift denial, revocation, disconnect recovery | Verified (SQLite + PG17) | `test_tool_broker.py`, `test_plugins.py`, `test_mcp.py`, `examples/plugin/smoke.py` |
| **Phase 6: Durable approvals, artifacts & sandbox** | Durable `Approval(mode="durable")` gates across restarts, audit trail, expiry handling, approval-gated `publish_report` SHA-256 artifacts (`--enable-artifacts`), fail-closed `PolicyEnforcedSandbox` with null-byte/path-traversal/network/allowlist checks, dry-run `/api/v1/sandbox/check`, Linux `bwrap` argv builder | SQLite, PG17 and fixed Linux isolation probe tested. Untrusted runtime gated. | `test_security_approvals.py`, `test_hardening_security.py` |
| **Phase 7: Evaluations, tracing & analytics** | Offline evaluation harness with baseline/candidate regression diff, automatic sanitized step/tool/eval/guard spans, OTLP JSON export, batched SQL workspace metrics | Verified (SQLite + PG17) | `test_observability.py`, `test_hardening_security.py` |
| **Phase 8: Checkpoints, offline replay, flight recorder, templates & scheduling** | Step-level checkpoints, idempotent fork/resume, zero-side-effect deterministic replay with status & finding diffs, read-only run failure diagnosis (`/diagnosis`), sanitized SHA-256 flight recorder bundles (`/flight-recorder`), 6 reusable workflow templates (including 3-specialist multi-agent triage), SHA-256 verified portable workflow export/import, and interval/5-field UTC cron schedules + manual trigger | Verified (SQLite + PG17) | `test_recovery_replay.py`, `test_flight_recorder_and_templates.py`, `test_hardening_security.py` |
| **Phase 9: Zero-server-dep SDK & expanded CLI** | Sync `AgentOSClient` & async `AsyncAgentOSClient` with full v1 API parity, context managers, GET retry, and complete remote CLI subcommands; sole dependency is `pydantic` | Verified | `test_sdk_cli.py`, `test_hardening_security.py`, wheel metadata check |
| **Phase 10: Local Web Dashboard & Visual DAG Studio** | Opt-in `--enable-ui` SPA at `/ui`, zero external CDNs, strict CSP (`script-src 'self'; style-src 'self'; frame-ancestors 'none'`), one-click zero-credit offline demo starter, drag-and-drop SVG DAG editor, Node Inspector (including `model_route`/`routing_mode`), 6 preset templates, portable bundle import/export, live execution DAG, automatic Diagnosis subtab & Flight Recorder export, trace waterfall + OTLP download, Free & Budget Model Gateway Studio (routing explanations, loopback discovery, health, analytics, token preflight, presets), approvals, evals, schedules, memory, sandbox tester | Verified locally (HTTP, CSP, Chrome 159) | `test_ui.py`, `tests/browser/dashboard.spec.cjs` (2/2 Playwright E2E journeys) |
| **Phase 11: Hosted JWT/RBAC, backups & deployment** | Hosted mode (`--profile hosted --hosted-config` + PostgreSQL `AGENTOS_DATABASE_URL`), HS256/RS256 JWT verification, RBAC (`viewer`/`operator`/`admin`), multi-tenant PG17 isolation, atomic `agentos db backup`/`restore` with SHA-256 verification, non-root `Dockerfile` and `docker-compose.yml` | Hosted CLI, API, backup and Ubuntu Compose smoke tested | `test_postgres_foundation.py`, `test_operations_deployment.py`, `test_hardening_security.py` |
| **Hardening: Secret protection & prompt-injection guards** | High-confidence secret rejection (`422 secret_detected`) on persisted writes & portable bundle imports, automatic complete-block PEM & credential redaction in trace attributes, approval reasons, and flight recorder exports, nonce boundary framing + heuristic prompt-injection telemetry spans (defense-in-depth, not complete security), workflow private-memory egress block (`model_egress_denied`), and SDK HTTP 3xx redirect denial | Verified | `test_hardening_security.py`, `test_persistence_guards.py`, `test_providers.py`, `test_free_budget_gateway.py`, `test_flight_recorder_and_templates.py`, `test_sdk_cli.py` |
| **Phase 12: Reference journey, examples & packaging** | Full end-to-end reference journey (approve, deny, restart, artifact, replay, evals, metrics), runnable examples (`approval-workflow`, `sdk-quickstart`, `plugin`, `release-review`), isolated `0.1.0rc2` wheel build & smoke | Verified | `test_release_readiness.py`, isolated wheel smoke |
| **Phase 13: Agent Studio, Playground, Multi-Agent Teams, Templates & Model Arena** | No-code versioned Agent Studio (`0012_agent_studio_teams_arena`, SHA-256 bundles, A2A Card export, workflow compile preview), SSE Agent Playground (tool calls, Timeline/Usage/Memory/Diagnosis, approvals, cancel/retry, SHA-256 reports), Multi-Agent Teams (6 patterns, cycle guard, 4 isolation modes, shared budgets, durable checkpoints/resume), 8 Agent Templates (`offline_demo` vs authorized local models), Model Arena (latency/tokens/SQL cost/JSON/tools/evals + fail-closed paid gate), and full SDK/UI parity | Verified (Ubuntu/Windows Python 3.12/3.13 CI + PG17 + Compose + Chrome 159) | `test_agent_studio.py`, `test_playground.py`, `test_teams.py`, `test_agent_templates.py`, `test_model_arena.py`, `test_studio_security.py`, `tests/browser/dashboard.spec.cjs` (3/3 journeys across 13 views), CI run `50052668154` |

---

## Remaining limitations and release blockers for v0.1.0 GA

The following checks remain open before a stable release.

1. **Live Model Provider Smoke (`requires_live_provider`)**: `test_configured_live_smoke` was intentionally not executed to avoid unauthorized paid API spend. Run once with explicit operator budget authorization (`AGENTOS_LIVE_SMOKE=enabled`, `AGENTOS_LIVE_CONFIG=<one-call-capped-config>`).
2. **Linux sandbox execution.** The fixed bubblewrap probe checks namespace separation, dropped capabilities, environment isolation, bounded scratch space, a read-only root, per-process limits, and timeout PID-namespace descendant cleanup (`--die-with-parent`). Runtime execution stays disabled (`available=False`) pending aggregate cgroup resource enforcement, seccomp syscall policy, and bounded output enforcement.
3. **Platform coverage.** Ubuntu CI exercises the evaluation Compose stack and PostgreSQL service lane. Native ARM64, macOS and production load, recovery and operational hardening remain unverified.
4. **Vector Embeddings**: The built-in `TermEmbeddings` uses deterministic 128-dimensional word hashing (no neural semantic embedding model) and one projector per local profile. Semantic embedding providers remain an opt-in future extension.
5. **Browser coverage**. Local Chrome 159 on Windows passed all 3 [browser journeys](docs/dashboard.md) across all 13 views (including `390px` narrow viewport checks, Agent Studio, Playground, Teams, Templates, and Model Arena). Other engines, real mobile devices, and self-hosted CI execution remain unverified.

---

### Operational limits

Provider RPM and TPM counters are local to one gateway process. The SQL workspace cap is shared. Unexpected termination can leave a conservative reservation. Prices are operator-supplied and usage relies on provider reports. The local inference check provides no evidence about public provider billing or rate-limit behavior. The Compose sample shares a privileged database role and is intended for isolated evaluation.

## Reproducible verification commands

```powershell
# 1. Static checks after the locked setup in CONTRIBUTING.md
uv lock --check
actionlint .github/workflows/ci.yml
uv run --locked --all-packages ruff check .
uv run --locked --all-packages ruff format --check .
uv run --locked --all-packages mypy packages
node --check packages/agentos-server/src/agentos_server/ui/app.js
git diff --check

# 2. Offline test suite
uv run --locked --all-packages pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"

# 3. PostgreSQL 17 + Qdrant service lane
$env:AGENTOS_TEST_QDRANT_BIN = "<absolute-path-to-qdrant>"
uv run --locked --all-packages python scripts/test_postgres.py --bin "<path-to-pg17-bin>"

# 4. Browser journey
npm ci --prefix tests/browser --ignore-scripts --no-audit --no-fund
npm test --prefix tests/browser

# 5. On a disposable Ubuntu host with bubblewrap, util-linux and Docker
uv run --locked --all-packages pytest -q tests/integration/test_linux_isolation.py
bash scripts/test_compose.sh

# 6. Distribution builds and isolated loopback example
uv build --package agentos-client --out-dir dist
uv build --package agentos-server --out-dir dist
uv run --locked --all-packages python examples/free-gateway/demo_local_gateway.py
```

The example uses mock loopback endpoints. To reproduce the separate inference check, use an installed local model with structured output, a private [gateway configuration](docs/model-gateway.md) and the `free-review` route in [workflow.json](examples/free-gateway/workflow.json). Restrict the route to the loopback provider, set both token prices to zero, use a 4096-token context and workspace token limit, set `max_calls` to 1 and `max_cost_nanos` to 0. Publish and submit the workflow on a new profile with `--enable-gateway`. Reopen that profile after restarting the server, inspect the checkpoint and budget, and verify the second model request returns 429.
