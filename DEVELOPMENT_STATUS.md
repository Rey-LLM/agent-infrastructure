# Development status

## Current phase and Git

Phases 1–12 are implemented and verified locally on Windows x64 (`0.1.0a1` release readiness). Main preserves all prior Codex foundations (Phases 1–4, native broker at `4434429`, trusted plugins at `3eb898f`, gateway inspection at `555868a`) and adds Phases 5–12 (scoped MCP client/server transports, durable approvals and artifact store, fail-closed sandbox, offline evaluations and OTLP tracing, checkpoints/replay/schedules, zero-server-dep SDK and expanded CLI, opt-in local dashboard and visual DAG editor, hosted JWT/RBAC, verified DB backup/restore, container deployment, and full reference journey release verification). Use `git log -1` and `git status --short --branch` to reconcile the exact checkout.

## Bootstrap and storage

Use `uv python install 3.12.16`, then `uv sync --locked --all-packages --group dev`. On Windows `py -3.13 -m uv` is a tested invocation. Initialize with `uv run --locked --all-packages agentos init --profile local`. Stop existing servers before `agentos db migrate`. The packaged Alembic head is `0010_checkpoints_schedules`. [Quick start](docs/quickstart.md) covers the loopback listener, authentication, and demo.

## Verified entry points

- Publish or validate strict JSON and YAML definitions. The bounded compiler preserves previous v1 digests. Submit pinned revisions with idempotency keys. Inspect runs, ordered events and node attempts over authenticated HTTP.
- `agentos demo --profile local` starts its own loopback listener. The two checklist agents and join run in separate committed attempts. Existing terminal runs keep their history.
- [ADR 0004](docs/adr/0004-node-leases.md) documents scoped claims, renewal, expiration, attempts, budgets, branch policies, retries, cancellation and the migration from whole-run transactions. Approvals fail closed.
- Enable the [Model Gateway](docs/model-gateway.md) on the local server with an operator-owned file and explicit flag. Authenticated endpoints cover generation, SSE, route capabilities, workspace budget and scoped request usage. Credentials resolve only at dispatch. Unknown and inconsistent usage retains its reservation.
- [Private memory and session state](docs/memory.md) persist across restarts. The packaged memory review exercises owner-scoped lexical context. Qdrant indexing is optional and requires a dedicated local service.
- The [native broker](docs/tool-broker.md) handles a read and a local SQL marker with held intents, dispatch checks, pinned manifests, fenced receipts and operator disablement. Inspect the tool catalog and run operations via authenticated HTTP.
- [Trusted read plugins](examples/plugin/README.md) require explicit activation, owner-only approvals and pinned workflow manifests. The sample ships as a separate package.
- Scoped [MCP client and server transports](docs/tool-broker.md) use the official MCP SDK (`mcp`) over stdio and authenticated loopback Streamable HTTP (`/mcp`). Clients require `--enable-mcp` and owner-only `mcp.json` with pinned tool schema digests, re-verifying schemas before every dispatch and denying drift or revocation. Servers require `--enable-mcp-server` or `agentos mcp-serve`.
- Durable approvals (`mode: "durable"`), effect-class policy checks, approval-gated workspace artifact publication (`publish_report` with `--enable-artifacts`), and a fail-closed sandbox boundary (`/api/v1/approvals`, `/api/v1/artifacts`, `/api/v1/sandbox/status`) persist across restarts and record audit trails.
- [Evaluations, tracing, and analytics](docs/observability.md) provide offline workflow evaluation suites and regression comparison (`/api/v1/evals/*`), automatic sanitized step/tool/eval trace spans with OTLP JSON export (`/api/v1/traces/*`), and live workspace metrics (`/api/v1/metrics`).
- [Checkpoints, replay, and scheduling](docs/recovery-and-scheduling.md) persist step-level snapshots (`/api/v1/runs/{run_id}/checkpoints`), fork new runs from checkpoints (`/api/v1/checkpoints/{checkpoint_id}/fork`), run zero-side-effect deterministic replay (`/api/v1/runs/{run_id}/replay`), and dispatch recurring interval schedules (`/api/v1/schedules/*`).
- [Python SDK and expanded CLI](docs/sdk-and-cli.md) provide typed `AgentOSClient` / `AsyncAgentOSClient` and CLI subcommands (`workflows`, `runs`, `tools`, `approvals`, `artifacts`, `memory`, `evals`, `traces`, `metrics`, `schedules`) in `agentos-client` with Pydantic as its sole runtime dependency.
- [Local Web Dashboard and visual DAG editor](docs/dashboard.md) (`--enable-ui`) serves a zero-CDN control plane at `/ui` under strict CSP (`script-src 'self'`, `frame-ancestors 'none'`), `X-Frame-Options: DENY`, and same-origin bearer auth.
- [Deployment and operations](docs/deployment.md) add verified JWT identity and workspace RBAC (`viewer`, `operator`, `admin`), atomic `agentos db backup` / `restore` with SHA-256 checksum enforcement, and hardened non-root `Dockerfile` and `docker-compose.yml`.

## Verification

Commands below ran locally with CPython 3.12.16 and 3.13.18, SQLite 3.55.0 and disposable PostgreSQL 17.12. Run Python commands with `uv run --locked --all-packages`.

| Gate | Result |
| --- | --- |
| `pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` | Exit 0, 127 passed on CPython 3.12.16 (36 service/live/sandbox-marked tests deselected), covering Phases 1–12: foundation, scheduler/leases, 56 gateway, memory, native broker, plugins, MCP stdio & Streamable HTTP, durable approvals & artifacts, fail-closed sandbox, evals/OTLP/metrics, checkpoints/replay/schedules, SDK/CLI, opt-in UI, hosted JWT/RBAC, DB backup/restore, and full reference journey release checks. |
| `python scripts/test_postgres.py --bin <local-bin>` | Prior baseline exit 0 (30 passed with PostgreSQL 17.12 and Qdrant 1.20.3); new MCP, approval, observability, and recovery suites are parameterized for PostgreSQL and require local `initdb`/`pg_ctl`/`createdb` binaries to execute the service lane. |
| `ruff check .`, `ruff format --check .`, `mypy packages`, `git diff --check` | Exit 0. 101 files formatted; strict type checking covered 57 source files. |
| Build and install client, server and sample wheels using the [isolated smoke procedure](examples/plugin/README.md) | Exit 0. Built `agentos-client`, `agentos-server`, and `agentos-example-notes` wheels, installed into a fresh venv away from the checkout, initialized schema `0010_checkpoints_schedules`, verified plugin activation and deactivation denial. |

## Open gates and next task

Phases 1–12 local implementation is complete. Remaining external/environment gates before production cutover: run the disposable PostgreSQL 17 + Qdrant service lane (`python scripts/test_postgres.py --bin <pg-bin>`) where PostgreSQL binaries are provisioned, execute authorized live provider smoke checks (`AGENTOS_LIVE_SMOKE=enabled`), verify Linux container/bubblewrap sandbox isolation on a Linux host, and validate cross-platform (Linux/macOS) CI lanes. See [roadmap](ROADMAP.md) and [threat model](docs/security/threat-model.md).
