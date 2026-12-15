# Development status

## Current phase and Git

Phase 10 is complete; proceeding to Phase 11 (hosted identity/RBAC, backup/restore, container deployment, and operations). Main includes Phases 1–9 plus Phase 10 opt-in local Web Dashboard and visual DAG editor (`--enable-ui`). Use `git log -1` and `git status --short --branch` to reconcile the exact checkout.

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

## Verification

Commands below ran locally with CPython 3.12.16 and 3.13.18, SQLite 3.55.0 and disposable PostgreSQL 17.12. Run Python commands with `uv run --locked --all-packages`.

| Gate | Result |
| --- | --- |
| `pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` | Exit 0, 116 passed on CPython 3.12.16, including 56 gateway, 9 native broker, 8 plugin, 8 MCP, 5 security/approval, and 2 Phase 7 evaluation/tracing/metrics checks. |
| `python scripts/test_postgres.py --bin <local-bin>` | Exit 0, 30 passed on 3.12.16 with `AGENTOS_TEST_QDRANT_BIN` set to Qdrant 1.20.3 (prior lane baseline; MCP, approval, and observability tests parameterized for PostgreSQL). |
| `ruff check .`, `ruff format --check .`, `mypy packages`, `git diff --check` | Exit 0. Strict type checking covered 55 source files. |
| Build and install client, server and sample wheels using the [isolated smoke procedure](examples/plugin/README.md) | Exit 0. Imported gateway and memory modules, checked package data, ran init, demo and doctor away from the checkout. Two model calls, eight ordered events, no provider. Installed plugin succeeded, restart without activation rejected the pinned revision. |

## Open gates and next task

Proceed to Phase 11: hosted identity/RBAC verification (JWT/OIDC workspace claims), database backup/restore tooling, container deployment (`Dockerfile`, `docker-compose.yml`), and operations guide. See [roadmap](ROADMAP.md) and [threat model](docs/security/threat-model.md).
