# Development status

## Current phase and Git

Reviewed main from `216dc3a` through `3e0e94f`. Persistence safeguards shipped at `ab01331`. Checkpoint forks and replay corrections shipped at `1f6cd15`. The Chrome-tested dashboard shipped at `ad2ac5f`. Hosted startup and PostgreSQL provisioning shipped at `3316b8a`. Scheduler recovery and wake-ups shipped at `ec1a065`. CLI credential protection shipped at `55e65bc`. Evaluation validity shipped at `3e0e94f`.

This update builds on `3e0e94f` with the following verified public improvements:
- Completes contributor/community templates (`SECURITY.md`, `CODE_OF_CONDUCT.md`, `.github/ISSUE_TEMPLATE/*`, `.github/PULL_REQUEST_TEMPLATE.md`), SVG branding (`docs/images/agentos.svg`, `docs/images/banner.svg`), GitHub-hosted CI (`.github/workflows/ci.yml`), and explicit HTTP 3xx redirect denial in `AgentOSClient`.
- Adds the **Free & Budget AI Gateway** (`free_only`, `local_only`, `budget_controlled`, `quality_first`, `configured` routing modes; strict unknown-pricing rejection; native loopback `llama_cpp` family; `Retry-After` and `rpm_limit` health monitoring; loopback-only capability discovery; dry-run routing explanations; SQL cost/usage/fallback analytics; curated local/free presets; token preflight estimator; opt-in workflow `model_route`/`routing_mode` execution with private-memory egress protection `model_egress_denied`; and `examples/free-gateway/`).
- Adds read-only **Run Diagnosis** (`/api/v1/runs/{run_id}/diagnosis`), sanitized SHA-256 **Flight Recorder** exports (`/api/v1/runs/{run_id}/flight-recorder`), 6 curated reusable **Workflow Templates** (`/api/v1/templates`, including 3-specialist multi-agent incident triage), and integrity-checked **Portable Workflow Bundles** (`export`/`import`).
- Upgrades the local Web Dashboard with a one-click zero-credit offline demo starter, Diagnosis subtab, Flight Recorder download, portable bundle import/export, and the interactive Free & Budget Model Gateway Studio, verified in Chrome 159 Playwright tests with updated screenshots (`docs/images/*.png`).
- Polishes `README.md`, `AUDIT_REPORT.md`, `CHANGELOG.md`, `RELEASE_READINESS.md`, package metadata/READMEs (`packages/*/pyproject.toml`), [v0.1.0rc1 release notes & GitHub metadata](docs/releases/v0.1.0rc1.md), runnable examples (`examples/free-gateway/demo_local_gateway.py`, repeatable `examples/sdk-quickstart/quickstart.py`, `examples/approval-workflow/run_example.py`), and local private `OSS_APPLICATION_DRAFT.md` (gitignored).

See [audit](AUDIT_REPORT.md), [strategy](PRODUCT_STRATEGY.md), and [release gates](RELEASE_READINESS.md). Use `git log -1` and `git status --short --branch` to reconcile the exact checkout.

## Bootstrap and storage

Use `uv python install 3.12.16`, then `uv sync --locked --all-packages --group dev`. On Windows `py -3.13 -m uv` is a tested invocation. Initialize with `uv run --locked --all-packages agentos init --profile local`. Stop existing servers before `agentos db migrate` or `agentos db restore`. The packaged Alembic head is `0011_schedule_cron_and_indexes`. [Quick start](docs/quickstart.md) covers the loopback listener, authentication, and demo.

## Verified entry points

- Publish, list, validate, or export/import integrity-hashed portable bundles (`/api/v1/workflows`, `/api/v1/templates`). Submit pinned revisions with idempotency keys and inspect runs, ordered events, steps, diagnosis, sanitized flight recorder bundles, and tool receipts over authenticated HTTP.
- `agentos demo --profile local` starts its own loopback listener and runs the two checklist agents and join in separate committed attempts (`Model calls 2, cost USD 0`).
- [ADR 0004](docs/adr/0004-node-leases.md) documents scoped claims, renewal, expiration, attempts, budgets, branch policies, retries, cancellation, and fenced node transitions.
- Enable the [Free & Budget Model Gateway](docs/model-gateway.md) (`--enable-gateway`) for generation, SSE streaming, routing modes (`free_only`, `local_only`, `budget_controlled`, `quality_first`, `configured`), dry-run routing explanations (`/explain`), provider health (`/health`), loopback capability discovery (`/discover`), SQL cost/usage analytics (`/analytics`), presets (`/presets`), token preflight (`/estimate`), workspace budgets, and opt-in workflow node `model_route` execution.
- [Private memory and session state](docs/memory.md) enforce secret-leakage rejection (`422 secret_detected`), owner-scoped listing/search, optimistic session revisions and history (`/api/v1/state/{id}/history`), and optional local Qdrant vector projection with live SQL re-checks and outage fallback.
- The [native broker, trusted plugins, and scoped MCP transports](docs/tool-broker.md) support native reads/markers, explicitly activated plugins, and official `mcp` SDK client/server transports (stdio and authenticated loopback Streamable HTTP `/mcp` with 8 read-only tools, 3 resources, 1 prompt, JSON Schema validation, pinned schema drift denial, revocation, and disconnect recovery).
- [Durable approvals, workspace artifacts, and sandbox policy](docs/security/approvals.md) support restart-durable `Approval(mode="durable")` gates, approval-gated SHA-256 workspace artifacts (`publish_report` with `--enable-artifacts`), and a fail-closed sandbox boundary (`/api/v1/sandbox/status|policy|check`).
- [Evaluations, tracing, and analytics](docs/observability.md) provide offline workflow evaluation suites with strict regression diffs, automatic secret-redacted spans with OTLP JSON export, and batched workspace metrics.
- [Checkpoints, replay, flight recorder, templates, and scheduling](docs/recovery-and-scheduling.md) persist step-level snapshots with fork/resume, side-effect-free offline comparison with explicit incomplete reasons (`uncaptured_memory`, `uncaptured_tool_output`, `uncaptured_model_output`), read-only failure diagnosis, sanitized flight recorder bundles, and interval or 5-field UTC cron schedules with manual trigger.
- [Python SDK and expanded CLI](docs/sdk-and-cli.md) provide zero-server-dependency `AgentOSClient` / `AsyncAgentOSClient` (sole dependency: `pydantic`, explicit 3xx redirect denial) and full remote CLI parity in `agentos-client`.
- [Local Web Dashboard and Visual DAG Studio](docs/dashboard.md) (`--enable-ui`) serves a zero-CDN control plane at `/ui` under strict CSP (`script-src 'self'; style-src 'self'; frame-ancestors 'none'`).
- [Deployment and operations](docs/deployment.md) support hosted PostgreSQL + JWT/RBAC mode (`--profile hosted --hosted-config`), atomic `agentos db backup`/`restore` with SHA-256 verification, hardened non-root `Dockerfile`, and `docker-compose.yml`.

## Verification

Commands below ran locally on Windows x64 with CPython 3.12.16, SQLite 3.55.0, disposable PostgreSQL 17, Qdrant, Node 26.15, and Chrome 159.

| Gate | Result |
| --- | --- |
| `pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` | Exit 0, **168 passed**, 48 deselected (Python 3.12.16). Covers Phases 1–12 plus Free & Budget Model Gateway modes/discovery/analytics/workflow integration, private-memory egress block, flight recorder/diagnosis, reusable templates & portable bundles, secret guards, prompt-injection framing, sandbox validation, cron scheduling, UI hardening, evaluation validity, and SDK/CLI parity. |
| `python scripts/test_postgres.py --bin <pg17-bin>` with `AGENTOS_TEST_QDRANT_BIN=<qdrant>` | Exit 0, **47 passed** (169 deselected) against real disposable PostgreSQL 17 and real Qdrant. Covers storage migrations (`0011`), scheduler leases/crash recovery, gateway budget/analytics/routing precision, memory + live Qdrant outage/restart/reindex, broker/plugins/MCP, durable approvals & artifacts, evals/traces, checkpoints/replay/flight-recorder isolation/cron schedules, hosted PostgreSQL multi-tenant RBAC isolation, and repeatable fresh schema migration + real hosted HTTP startup. |
| `ruff check .`, `ruff format --check .`, `mypy packages`, `node --check .../app.js`, `git diff --check` | Exit 0. 123 files formatted cleanly, strict mypy covered 61 source files with 0 errors, UI JS syntax verified, all GitHub YAML valid, zero broken local markdown links, secret scan clean. |
| `npm.cmd test --prefix tests/browser` | Exit 0, **2/2 passed** in local Chrome 159 (Playwright 1.66.0). Verified initial 8-request scope, approval/denial/artifact/replay/fork/diagnosis journey, 390px narrow viewport widths across all 8 tabs, and Free & Budget Model Gateway studio (routing explanation, loopback discovery, token preflight, presets) with fresh screenshots in `docs/images/`. |
| Wheel build, isolated install & runnable examples | Exit 0. `uv lock --check` passed; built `agentos_client-0.1.0rc1-py3-none-any.whl` (sole dependency `pydantic<3,>=2.12`, complete metadata/URLs/README) and `agentos_server-0.1.0rc1-py3-none-any.whl`; verified isolated out-of-checkout wheel install (`agentos --version`, `init`, `doctor`, `demo`) and ran all runnable examples (`demo`, `examples/free-gateway/demo_local_gateway.py`, `examples/approval-workflow/run_example.py`, `examples/offline-regression/compare.py`, repeated `examples/sdk-quickstart/quickstart.py`). |

## Open gates and next task

Next: verify the GitHub Actions Linux/Windows workflows and the [Compose evaluation recipe](docs/deployment.md) on a host with Docker. Remaining GA release gates are authorized live provider smoke (`requires_live_provider`), implementing and verifying an actual Linux sandbox execution backend (`requires_sandbox`), and macOS/Linux host testing. See [roadmap](ROADMAP.md) and [threat model](docs/security/threat-model.md).
