# Development status

## Current phase and Git

Phase 6 is complete; proceeding to Phase 7 (evaluations, tracing, and observability analytics). Main includes Phases 1–5 plus Phase 6 durable approvals, workspace artifact store, policy gating, and fail-closed sandbox boundary. Use `git log -1` and `git status --short --branch` to reconcile the exact checkout.

## Bootstrap and storage

Use `uv python install 3.12.16`, then `uv sync --locked --all-packages --group dev`. On Windows `py -3.13 -m uv` is a tested invocation. Initialize with `uv run --locked --all-packages agentos init --profile local`. Stop existing servers before `agentos db migrate`. The packaged Alembic head is `0008_approvals_artifacts`. [Quick start](docs/quickstart.md) covers the loopback listener, authentication, and demo.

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

## Verification

Commands below ran locally with CPython 3.12.16 and 3.13.18, SQLite 3.55.0 and disposable PostgreSQL 17.12. Run Python commands with `uv run --locked --all-packages`.

| Gate | Result |
| --- | --- |
| `pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` | Exit 0, 114 passed on CPython 3.12.16, including 56 gateway, 9 native broker, 8 plugin, 8 MCP, and 5 Phase 6 security/approval/artifact/sandbox checks. |
| `python scripts/test_postgres.py --bin <local-bin>` | Exit 0, 30 passed on 3.12.16 with `AGENTOS_TEST_QDRANT_BIN` set to Qdrant 1.20.3 (prior lane baseline; MCP and Phase 6 approval tests parameterized for PostgreSQL). |
| `ruff check .`, `ruff format --check .`, `mypy packages`, `git diff --check` | Exit 0. Strict type checking covered 48 source files. |
| Build and install client, server and sample wheels using the [isolated smoke procedure](examples/plugin/README.md) | Exit 0. Imported gateway and memory modules, checked package data, ran init, demo and doctor away from the checkout. Two model calls, eight ordered events, no provider. Installed plugin succeeded, restart without activation rejected the pinned revision. |

## Open gates and next task

Proceed to Phase 7: evaluation datasets and harness, structured tracing/spans, and workspace analytics/metrics endpoints. Remote unauthenticated MCP, live provider billing evidence, provisioned Linux sandbox host verification, and non-Windows compatibility remain gated. See [roadmap](ROADMAP.md) and [threat model](docs/security/threat-model.md).
