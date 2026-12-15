# AgentOS v0.1.0rc1 Release Readiness Report

## Executive summary

AgentOS `0.1.0rc1` implements and locally verifies all twelve architecture phases plus a comprehensive engineering hardening pass on Windows x64 (CPython 3.12.16, SQLite 3.55.0, disposable PostgreSQL 17, and Qdrant).

- **Offline integration & security suite**: **139 passed**, 0 failed (`pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"`).
- **Disposable PostgreSQL 17 + Qdrant service suite**: **37 passed**, 0 failed (`scripts/test_postgres.py` with `AGENTOS_TEST_QDRANT_BIN`).
- **Combined local test coverage**: **176 / 177 total tests passing (99.4%)**. The sole unexecuted test is `tests/integration/test_providers.py::test_configured_live_smoke`, which requires explicit paid-API authorization (`AGENTOS_LIVE_SMOKE=enabled`) and was intentionally not run without approval.
- **Static analysis & packaging**: `ruff check .` (0 errors), `ruff format --check .` (108 files formatted), `mypy packages` (`strict = true`, 59 source files, 0 errors), `node --check` on UI JS (0 errors), `git diff --check` (0 errors), and isolated out-of-checkout wheel packaging & smoke test (`agentos-client==0.1.0rc1`, `agentos-server==0.1.0rc1`, `agentos-example-notes==1.0.0`, Alembic head `0011_schedule_cron_and_indexes`).

> [!NOTE]
> **Master prompt provenance**: No standalone `MASTER PROMPT` file exists in this repository or its Git history. All requirements were audited against `ARCHITECTURE.md`, `ROADMAP.md`, `DEVELOPMENT_STATUS.md`, `docs/security/threat-model.md`, `AGENTS.md`, and every item of the 12-part engineering hardening directive.

---

## Requirement-by-requirement verification matrix

| Area / Requirement | Implementation | Verified Status | Evidence |
| --- | --- | --- | --- |
| **Phase 1: Local-first foundation & HTTP boundary** | Loopback-only listener, owner-only ACLs, private SQLite WAL, Alembic migrations (`0001`–`0011`), RFC 9457 errors, Host/Origin/proxy guards | Verified | `test_local_foundation.py`, `test_postgres_foundation.py` |
| **Phase 2: Orchestration & durable DAG scheduler** | Bounded JSON/YAML workflow compiler, immutable scoped revisions, per-node leases/fences, conditional branches, collect/fail-fast joins, retries, worker crash recovery | Verified (SQLite + PG17) | `test_workflow_http.py`, `test_fixture_runs.py`, `test_scheduler.py` |
| **Phase 3: Model Gateway & budget accounting** | Opt-in `--enable-gateway`, 5 wire families (OpenAI, Anthropic, Gemini, Ollama, Compatible), SSE/NDJSON normalization, route capability inspection, exact nanodollar SQL budget holds & settlement | Verified (synthetic HTTP + PG17); Live API spend gated | `test_providers.py` (56 offline + 7 PG17 tests) |
| **Phase 4: Private memory, session state & Qdrant** | Actor-scoped SQL memory with TTL/revocation, optimistic session revisions + history, lexical retrieval, optional Qdrant vector projection with live SQL re-check & outage fallback | Verified (SQLite + PG17 + live Qdrant) | `test_memory.py` (including real Qdrant outage/restart/reindex tests) |
| **Phase 5: Tool broker, trusted plugins & MCP** | Fenced broker receipts, idempotent markers, explicitly activated plugins, official `mcp` SDK client & server (stdio + authenticated loopback Streamable HTTP `/mcp`), 8 read-only MCP tools, 3 MCP resources, 1 MCP prompt, JSON Schema validation, schema drift denial, revocation, disconnect recovery | Verified (SQLite + PG17) | `test_tool_broker.py`, `test_plugins.py`, `test_mcp.py`, `examples/plugin/smoke.py` |
| **Phase 6: Durable approvals, artifacts & sandbox** | Durable `Approval(mode="durable")` gates across restarts, audit trail, expiry handling, approval-gated `publish_report` SHA-256 artifacts (`--enable-artifacts`), fail-closed `PolicyEnforcedSandbox` with null-byte/path-traversal/network/allowlist checks, dry-run `/api/v1/sandbox/check`, Linux `bwrap` argv builder | Verified (SQLite + PG17); Live Linux bwrap host gated | `test_security_approvals.py`, `test_hardening_security.py` |
| **Phase 7: Evaluations, tracing & analytics** | Offline evaluation harness with baseline/candidate regression diff, automatic sanitized step/tool/eval/guard spans, OTLP JSON export, batched SQL workspace metrics | Verified (SQLite + PG17) | `test_observability.py`, `test_hardening_security.py` |
| **Phase 8: Checkpoints, offline replay & scheduling** | Step-level checkpoints, idempotent fork/resume, zero-side-effect deterministic replay with status & finding diffs, interval and 5-field UTC cron schedules + manual trigger | Verified (SQLite + PG17) | `test_recovery_replay.py`, `test_hardening_security.py` |
| **Phase 9: Zero-server-dep SDK & expanded CLI** | Sync `AgentOSClient` & async `AsyncAgentOSClient` with full v1 API parity, context managers, GET retry, and complete remote CLI subcommands; sole dependency is `pydantic` | Verified | `test_sdk_cli.py`, `test_hardening_security.py`, wheel metadata check |
| **Phase 10: Local Web Dashboard & Visual DAG Studio** | Opt-in `--enable-ui` SPA at `/ui`, zero external CDNs, strict CSP (`script-src 'self'; style-src 'self'; frame-ancestors 'none'`), drag-and-drop SVG DAG editor, Node Inspector, preset templates, workflow library, live execution DAG, trace waterfall + OTLP download, approvals, evals, gateway, schedules, memory, sandbox tester | Verified (HTTP, CSP, JS syntax) | `test_ui.py`, `node --check app.js` |
| **Phase 11: Hosted JWT/RBAC, backups & deployment** | Hosted mode (`--profile hosted --hosted-config` + PostgreSQL `AGENTOS_DATABASE_URL`), HS256/RS256 JWT verification, RBAC (`viewer`/`operator`/`admin`), multi-tenant PG17 isolation, atomic `agentos db backup`/`restore` with SHA-256 verification, non-root `Dockerfile` and `docker-compose.yml` | Verified (SQLite + PG17) | `test_operations_deployment.py`, `test_hardening_security.py` |
| **Hardening: Secret protection & prompt-injection guards** | High-confidence secret rejection (`422 secret_detected`) on memory writes, automatic secret redaction in trace attributes and approval reasons, prompt-injection detection + nonce boundary framing + sanitized security trace spans | Verified | `test_hardening_security.py`, `test_providers.py` |
| **Phase 12: Reference journey, examples & packaging** | Full end-to-end reference journey (approve, deny, restart, artifact, replay, evals, metrics), runnable examples (`approval-workflow`, `sdk-quickstart`, `plugin`, `release-review`), isolated `0.1.0rc1` wheel build & smoke | Verified | `test_release_readiness.py`, isolated wheel smoke |

---

## Remaining limitations and release blockers for v0.1.0 GA

These items are explicitly **not** fabricated and remain open before promoting `0.1.0rc1` to a production `0.1.0` GA release:

1. **Live Model Provider Smoke (`requires_live_provider`)**: `test_configured_live_smoke` was intentionally not executed to avoid unauthorized paid API spend. Run once with explicit operator budget authorization (`AGENTOS_LIVE_SMOKE=enabled`, `AGENTOS_LIVE_CONFIG=<one-call-capped-config>`).
2. **Linux Sandbox Host Verification (`requires_sandbox`)**: `PolicyEnforcedSandbox` fails closed on Windows x64 and validates policy/arguments/Linux `bwrap` command construction, but live Linux kernel namespace execution (`bubblewrap` / OCI container isolation) must be verified on a provisioned Linux host before enabling untrusted code execution.
3. **Cross-Platform CI Verification (Linux & macOS)**: All verification in this checkout ran on Windows x64 (CPython 3.12.16). Execute the offline suite, PostgreSQL + Qdrant service lane, and `Dockerfile` container build on Linux x64/arm64 and macOS before tagging `v0.1.0`.
4. **Vector Embeddings**: The built-in `TermEmbeddings` uses deterministic 128-dimensional word hashing (no neural semantic embedding model) and one projector per local profile. Semantic embedding providers remain an opt-in future extension.
5. **Browser E2E Automation**: The `/ui` dashboard is verified for strict CSP, zero external assets, zero token leakage, JS syntax (`node --check`), and live backing API integration, but has not been driven through a headless Chromium E2E test runner in CI.

---

## Reproducible verification commands

```powershell
# 1. Static checks (lint, format, strict mypy, UI JS syntax, diff check)
uv run --locked --all-packages ruff check .
uv run --locked --all-packages ruff format --check .
uv run --locked --all-packages mypy packages
node --check packages/agentos-server/src/agentos_server/ui/app.js
git diff --check

# 2. Full offline test suite (139 tests)
uv run --locked --all-packages pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"

# 3. Full PostgreSQL 17 + Qdrant service lane (37 tests)
$env:AGENTOS_TEST_QDRANT_BIN = "<absolute-path-to-qdrant>"
uv run --locked --all-packages python scripts/test_postgres.py --bin "<path-to-pg17-bin>"

# 4. Isolated wheel build & plugin smoke test
# See examples/plugin/README.md for exact PowerShell steps
```
