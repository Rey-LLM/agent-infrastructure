# AgentOS v0.1.0rc1 Release Readiness Report

## Executive summary

AgentOS remains a release candidate. The table records evidence by subsystem. A passing test count measures executed scenarios only. See [audit findings](AUDIT_REPORT.md) and [current verification](DEVELOPMENT_STATUS.md) for the environment and scope.

The Windows baseline reproduced 139 offline tests and 37 local service tests. The only opt-in live model test requires separate authorization. No executable Linux sandbox backend ships here. A sandbox marker alone does not establish execution evidence.

---

## Requirement-by-requirement verification matrix

| Area / Requirement | Implementation | Verified Status | Evidence |
| --- | --- | --- | --- |
| **Phase 1: Local-first foundation & HTTP boundary** | Loopback-only listener, owner-only ACLs, private SQLite WAL, Alembic migrations (`0001`–`0011`), RFC 9457 errors, Host/Origin/proxy guards | Verified | `test_local_foundation.py`, `test_postgres_foundation.py` |
| **Phase 2: Orchestration & durable DAG scheduler** | Bounded JSON/YAML workflow compiler, immutable scoped revisions, per-node leases/fences, conditional branches, collect/fail-fast joins, retries, worker crash recovery | Verified (SQLite + PG17) | `test_workflow_http.py`, `test_fixture_runs.py`, `test_scheduler.py` |
| **Phase 3: Free & Budget Model Gateway & budget accounting** | Opt-in `--enable-gateway`, 6 wire families (OpenAI, Anthropic, Gemini, Ollama, `llama_cpp`, Compatible), routing modes (`configured`, `free_only`, `local_only`, `budget_controlled`, `quality_first`), unknown pricing never treated as free, `Retry-After` & `rpm_limit` health monitor, loopback-only capability discovery, dry-run routing explanations, SQL cost/usage analytics, curated presets, token preflight estimator, and opt-in workflow `model_route` integration with private-memory egress protection | Verified (synthetic HTTP + PG17); Live API spend gated | `test_providers.py`, `test_free_budget_gateway.py` |
| **Phase 4: Private memory, session state & Qdrant** | Actor-scoped SQL memory with TTL/revocation, optimistic session revisions + history, lexical retrieval, optional Qdrant vector projection with live SQL re-check & outage fallback | Verified (SQLite + PG17 + live Qdrant) | `test_memory.py` (including real Qdrant outage/restart/reindex tests) |
| **Phase 5: Tool broker, trusted plugins & MCP** | Fenced broker receipts, idempotent markers, explicitly activated plugins, official `mcp` SDK client & server (stdio + authenticated loopback Streamable HTTP `/mcp`), 8 read-only MCP tools, 3 MCP resources, 1 MCP prompt, JSON Schema validation, schema drift denial, revocation, disconnect recovery | Verified (SQLite + PG17) | `test_tool_broker.py`, `test_plugins.py`, `test_mcp.py`, `examples/plugin/smoke.py` |
| **Phase 6: Durable approvals, artifacts & sandbox** | Durable `Approval(mode="durable")` gates across restarts, audit trail, expiry handling, approval-gated `publish_report` SHA-256 artifacts (`--enable-artifacts`), fail-closed `PolicyEnforcedSandbox` with null-byte/path-traversal/network/allowlist checks, dry-run `/api/v1/sandbox/check`, Linux `bwrap` argv builder | Verified (SQLite + PG17); Live Linux bwrap host gated | `test_security_approvals.py`, `test_hardening_security.py` |
| **Phase 7: Evaluations, tracing & analytics** | Offline evaluation harness with baseline/candidate regression diff, automatic sanitized step/tool/eval/guard spans, OTLP JSON export, batched SQL workspace metrics | Verified (SQLite + PG17) | `test_observability.py`, `test_hardening_security.py` |
| **Phase 8: Checkpoints, offline replay, flight recorder, templates & scheduling** | Step-level checkpoints, idempotent fork/resume, zero-side-effect deterministic replay with status & finding diffs, read-only run failure diagnosis (`/diagnosis`), sanitized SHA-256 flight recorder bundles (`/flight-recorder`), 6 reusable workflow templates (including 3-specialist multi-agent triage), SHA-256 verified portable workflow export/import, and interval/5-field UTC cron schedules + manual trigger | Verified (SQLite + PG17) | `test_recovery_replay.py`, `test_flight_recorder_and_templates.py`, `test_hardening_security.py` |
| **Phase 9: Zero-server-dep SDK & expanded CLI** | Sync `AgentOSClient` & async `AsyncAgentOSClient` with full v1 API parity, context managers, GET retry, and complete remote CLI subcommands; sole dependency is `pydantic` | Verified | `test_sdk_cli.py`, `test_hardening_security.py`, wheel metadata check |
| **Phase 10: Local Web Dashboard & Visual DAG Studio** | Opt-in `--enable-ui` SPA at `/ui`, zero external CDNs, strict CSP (`script-src 'self'; style-src 'self'; frame-ancestors 'none'`), one-click zero-credit offline demo starter, drag-and-drop SVG DAG editor, Node Inspector (including `model_route`/`routing_mode`), 6 preset templates, portable bundle import/export, live execution DAG, automatic Diagnosis subtab & Flight Recorder export, trace waterfall + OTLP download, Free & Budget Model Gateway Studio (routing explanations, loopback discovery, health, analytics, token preflight, presets), approvals, evals, schedules, memory, sandbox tester | Verified locally (HTTP, CSP, Chrome 159) | `test_ui.py`, `tests/browser/dashboard.spec.cjs` (2/2 Playwright E2E journeys) |
| **Phase 11: Hosted JWT/RBAC, backups & deployment** | Hosted mode (`--profile hosted --hosted-config` + PostgreSQL `AGENTOS_DATABASE_URL`), HS256/RS256 JWT verification, RBAC (`viewer`/`operator`/`admin`), multi-tenant PG17 isolation, atomic `agentos db backup`/`restore` with SHA-256 verification, non-root `Dockerfile` and `docker-compose.yml` | Hosted CLI, API and backup tested, containers unverified | `test_postgres_foundation.py`, `test_operations_deployment.py`, `test_hardening_security.py` |
| **Hardening: Secret protection & prompt-injection guards** | High-confidence secret rejection (`422 secret_detected`) on persisted writes & portable bundle imports, automatic complete-block PEM & credential redaction in trace attributes, approval reasons, and flight recorder exports, nonce boundary framing + heuristic prompt-injection telemetry spans (defense-in-depth, not complete security), workflow private-memory egress block (`model_egress_denied`), and SDK HTTP 3xx redirect denial | Verified | `test_hardening_security.py`, `test_persistence_guards.py`, `test_providers.py`, `test_free_budget_gateway.py`, `test_flight_recorder_and_templates.py`, `test_sdk_cli.py` |
| **Phase 12: Reference journey, examples & packaging** | Full end-to-end reference journey (approve, deny, restart, artifact, replay, evals, metrics), runnable examples (`approval-workflow`, `sdk-quickstart`, `plugin`, `release-review`), isolated `0.1.0rc1` wheel build & smoke | Verified | `test_release_readiness.py`, isolated wheel smoke |

---

## Remaining limitations and release blockers for v0.1.0 GA

The following checks remain open before a stable release.

1. **Live Model Provider Smoke (`requires_live_provider`)**: `test_configured_live_smoke` was intentionally not executed to avoid unauthorized paid API spend. Run once with explicit operator budget authorization (`AGENTOS_LIVE_SMOKE=enabled`, `AGENTOS_LIVE_CONFIG=<one-call-capped-config>`).
2. **Linux sandbox execution**. The provided backend always denies execution. An argument builder and policy checks are covered. Implement an executor and verify isolation, resource limits and cleanup on a provisioned Linux host before running untrusted programs.
3. **Cross-Platform CI Verification (Linux & macOS)**: All verification in this checkout ran on Windows x64 (CPython 3.12.16). Execute the offline suite, PostgreSQL + Qdrant service lane, and `Dockerfile` container build on Linux x64/arm64 and macOS before tagging `v0.1.0`.
4. **Vector Embeddings**: The built-in `TermEmbeddings` uses deterministic 128-dimensional word hashing (no neural semantic embedding model) and one projector per local profile. Semantic embedding providers remain an opt-in future extension.
5. **Browser coverage**. Local Chrome 159 on Windows passed both [browser journeys](docs/dashboard.md) (including 390px narrow viewport checks and the Free & Budget Model Gateway studio). Other engines, real mobile devices, and self-hosted CI execution remain unverified.

---

## Reproducible verification commands

```powershell
# 1. Static checks (lint, format, strict mypy, UI JS syntax, diff check)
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

# 5. Isolated wheel build & plugin smoke test
# See examples/plugin/README.md for exact PowerShell steps
```
