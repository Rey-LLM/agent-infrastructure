# Development status

## Current phase and Git

Reviewed main from `216dc3a` and reproduced 139 offline and 37 service tests. Persistence safeguards shipped at `ab01331`. Checkpoint forks and replay corrections shipped at `1f6cd15`. The Chrome-tested dashboard shipped at `ad2ac5f`. Hosted startup and PostgreSQL provisioning shipped at `3316b8a`. Scheduler recovery and wake-ups shipped at `ec1a065`. CLI credential protection shipped at `55e65bc`. This update covers offline evaluation validity on the 0.1.0rc1 development line. See [audit](AUDIT_REPORT.md), [strategy](PRODUCT_STRATEGY.md) and [release gates](RELEASE_READINESS.md). Use `git log -1` and `git status --short --branch` to reconcile the exact checkout.

## Bootstrap and storage

Use `uv python install 3.12.16`, then `uv sync --locked --all-packages --group dev`. On Windows `py -3.13 -m uv` is a tested invocation. Initialize with `uv run --locked --all-packages agentos init --profile local`. Stop existing servers before `agentos db migrate` or `agentos db restore`. The packaged Alembic head is `0011_schedule_cron_and_indexes`. [Quick start](docs/quickstart.md) covers the loopback listener, authentication, and demo.

## Verified entry points

- Publish, list, or validate strict JSON and YAML definitions (`/api/v1/workflows`). Submit pinned revisions with idempotency keys and inspect runs, ordered events, steps, and tool receipts over authenticated HTTP.
- `agentos demo --profile local` starts its own loopback listener and runs the two checklist agents and join in separate committed attempts.
- [ADR 0004](docs/adr/0004-node-leases.md) documents scoped claims, renewal, expiration, attempts, budgets, branch policies, retries, cancellation, and fenced node transitions.
- Enable the [Model Gateway](docs/model-gateway.md) (`--enable-gateway`) for generation, SSE streaming, route capabilities, workspace budget, and scoped request usage with conservative accounting and prompt-injection boundary framing.
- [Private memory and session state](docs/memory.md) enforce secret-leakage rejection (`422 secret_detected`), owner-scoped listing/search, optimistic session revisions and history (`/api/v1/state/{id}/history`), and optional local Qdrant vector projection with live SQL re-checks and outage fallback.
- The [native broker, trusted plugins, and scoped MCP transports](docs/tool-broker.md) support native reads/markers, explicitly activated plugins, and official `mcp` SDK client/server transports (stdio and authenticated loopback Streamable HTTP `/mcp` with 8 read-only tools, 3 resources, 1 prompt, JSON Schema validation, pinned schema drift denial, revocation, and disconnect recovery).
- [Durable approvals, workspace artifacts, and sandbox policy](docs/security/approvals.md) support restart-durable `Approval(mode="durable")` gates, approval-gated SHA-256 workspace artifacts (`publish_report` with `--enable-artifacts`), and a fail-closed sandbox boundary (`/api/v1/sandbox/status|policy|check`).
- [Evaluations, tracing, and analytics](docs/observability.md) provide offline workflow evaluation suites with regression diffs, automatic secret-redacted spans with OTLP JSON export, and batched workspace metrics.
- [Checkpoints, replay, and scheduling](docs/recovery-and-scheduling.md) persist step-level snapshots with fork/resume, side-effect-free offline comparison with explicit incomplete results, and interval or 5-field UTC cron schedules with manual trigger.
- [Python SDK and expanded CLI](docs/sdk-and-cli.md) provide zero-server-dependency `AgentOSClient` / `AsyncAgentOSClient` (sole dependency: `pydantic`) and full remote CLI parity in `agentos-client`.
- [Local Web Dashboard and Visual DAG Studio](docs/dashboard.md) (`--enable-ui`) serves a zero-CDN control plane at `/ui` under strict CSP (`script-src 'self'; style-src 'self'; frame-ancestors 'none'`).
- [Deployment and operations](docs/deployment.md) support hosted PostgreSQL + JWT/RBAC mode (`--profile hosted --hosted-config`), atomic `agentos db backup`/`restore` with SHA-256 verification, hardened non-root `Dockerfile`, and `docker-compose.yml`.

## Verification

Commands below ran locally on Windows x64 with CPython 3.12.16, SQLite 3.55.0, disposable PostgreSQL 17, and Qdrant.

| Gate | Result |
| --- | --- |
| `pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` | Exit 0, 150 passed, 45 deselected at `ec1a065` on both Python 3.12.16 and 3.13.18. After the CLI credential changes, `pytest -q tests/integration/test_sdk_cli.py tests/integration/test_release_readiness.py` passed all 11 cases on each interpreter. Covers Phases 1–12 plus secret guards, prompt-injection framing, sandbox validation, cron scheduling, UI hardening, and full SDK/CLI parity. |
| `python scripts/test_postgres.py --bin <pg17-bin>` with `AGENTOS_TEST_QDRANT_BIN=<qdrant>` | Exit 0, **44 passed** (161 deselected) against real disposable PostgreSQL 17 and real Qdrant. Covers storage migrations (`0011`), scheduler leases/crash recovery, 7 gateway budget/precision checks, 5 memory + live Qdrant outage/restart/reindex checks, 8 broker + plugin + MCP checks, durable approvals & artifacts, evals/traces, checkpoints/replay/cron schedules, hosted PostgreSQL multi-tenant RBAC isolation, repeatable fresh schema migration real hosted HTTP startup, schedule queue deferral and final slot contention. |
| `ruff check .`, `ruff format --check .`, `mypy packages`, `node --check .../app.js`, `git diff --check` | Exit 0. Formatting verified, strict mypy covered 59 source files with 0 errors; UI JS syntax verified. |
| `npm test --prefix tests/browser -- --repeat-each=2` | Both local Chrome 158 runs and a fresh npm install plus browser rerun after scheduler changes passed on Windows with Node 26.15 and Playwright 1.66.0. See [browser verification](docs/dashboard.md) for the disposable profile and coverage. |
| Isolated `v0.1.0rc1` wheel build and [plugin smoke procedure](examples/plugin/README.md) | Exit 0. Built `agentos-client==0.1.0rc1`, `agentos-server==0.1.0rc1`, and `agentos-example-notes==1.0.0`, installed into a fresh venv away from the checkout, verified `agentos --version` (`0.1.0rc1`), initialized schema `0011_schedule_cron_and_indexes`, and passed plugin activation + deactivation denial checks. |

## Open gates and next task

The [offline regression example](docs/observability.md) found the missing rollback check over HTTP. Five offline observability tests and the service lane cover the new criteria. Next complete contributor and release documentation. [Benchmark results](docs/performance.md) measure the scheduler change on fresh SQLite databases. Verify the [Compose evaluation recipe](docs/deployment.md) on a machine with Docker. Configuration parsing passed here. Remaining gates include authorized provider smoke, implementing and verifying actual sandbox execution, and Linux/macOS compatibility. See [roadmap](ROADMAP.md) and [threat model](docs/security/threat-model.md).
