# Development status

## Current phase and Git

Phase 5 native tool broker verified on Windows x64. Phase 2 was pushed as 60950db, Phase 3 as eb9a364 and Phase 4 as 1735715. This record accompanies the native broker commit on main. Use `git log -1` and `git status --short --branch` to reconcile the exact checkout.

## Bootstrap and storage

Use `uv python install 3.12.16`, then `uv sync --locked --all-packages --group dev`. On Windows `py -3.13 -m uv` is a tested invocation. Initialize with `uv run --locked --all-packages agentos init --profile local`. Stop existing servers before `agentos db migrate`. The packaged Alembic head is `0007_tool_operations`. [Quick start](docs/quickstart.md) covers the loopback listener, authentication, and demo.

## Verified entry points

- Publish or validate strict JSON and YAML definitions. The bounded compiler preserves previous v1 digests. Submit pinned revisions with idempotency keys. Inspect runs, ordered events and node attempts over authenticated HTTP.
- `agentos demo --profile local` starts its own loopback listener. The two checklist agents and join run in separate committed attempts. Existing terminal runs keep their history.
- [ADR 0004](docs/adr/0004-node-leases.md) documents scoped claims, renewal, expiration, attempts, budgets, branch policies, retries, cancellation and the migration from whole-run transactions. Approvals fail closed.
- Enable the [Model Gateway](docs/model-gateway.md) on the local server with an operator-owned file and explicit flag. Authenticated endpoints cover generation, SSE and scoped request usage. Credentials resolve only at dispatch. Unknown usage holds its reservation.
- [Private memory and session state](docs/memory.md) persist across restarts. The packaged memory review exercises owner-scoped lexical context. Qdrant indexing is optional and requires a dedicated local service.
- The [native broker](docs/tool-broker.md) handles a read and a local SQL marker with held intents, dispatch checks, pinned manifests, fenced receipts and operator disablement. Inspect the tool catalog and run operations via authenticated HTTP.

## Verification

Commands below ran locally with CPython 3.12.16 and 3.13.18, SQLite 3.55.0 and disposable PostgreSQL 17.12. Run Python commands with `uv run --locked --all-packages`.

| Gate | Result |
| --- | --- |
| `pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` | Exit 0, 89 passed per Python version, including 52 gateway tests and 9 native broker checks. Real CLI and loopback demo, guarded network, restart, cancellation, upgrade, YAML and graph validation. |
| `python scripts/test_postgres.py --bin <local-bin>` | Exit 0, 27 passed on 3.12.16 with `AGENTOS_TEST_QDRANT_BIN` set to Qdrant 1.20.3. Includes a real loopback outage, restart, reindex, SQL revocation and projection checks on both databases, concurrent budget reservations, fallback settlement, and interruption. Same scheduler tests as SQLite, including abrupt child exit, takeover after expiry, stale and duplicate completion, raced join, budget denial and rollback. Includes 8 PostgreSQL broker cases for schema drift, revocation, disconnect, invalid outputs, cancellation, expiry and duplicate dispatch. |
| `ruff check .`, `ruff format --check .`, `mypy packages`, `git diff --check` | Exit 0. Strict type checking covered 41 source files. |
| Build client and server with `uv build --package <name>`, install both wheels with locked constraints into a fresh 3.12.16 environment | Exit 0. Imported gateway and memory modules, checked package data, ran init, demo and doctor away from the checkout. Two model calls, eight ordered events, no provider. |

## Open gates and next task

Continue Phase 5 by testing explicit trusted plugin registration and denial with an installed example, then add scoped MCP sessions. The current broker accepts only native fixture tools. No MCP transport, plugin import or external side effect is enabled. The current vector implementation uses deterministic hashed words and one projector per local profile. Session history persists until profile removal. Five provider families passed synthetic wire tests over local HTTP. Live requests, billing evidence, hosted identity, external effects, sandbox and non-Windows compatibility remain gated. Gateway tool continuation covers one paired round, and fixture checks use the offline model. See [roadmap](ROADMAP.md) and [threat model](docs/security/threat-model.md).
