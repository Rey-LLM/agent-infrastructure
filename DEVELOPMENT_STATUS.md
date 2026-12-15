# Development status

## Current phase and Git

Phase 2 fixture orchestration verified locally on Windows x64. Started from clean main at c7f1b4f. This record accompanies the node scheduler commit. Use `git log -1` and `git status --short --branch` to reconcile the exact checkout.

## Bootstrap and storage

Use `uv python install 3.12.16`, then `uv sync --locked --all-packages --group dev`. On Windows `py -3.13 -m uv` is a tested invocation. Initialize with `uv run --locked --all-packages agentos init --profile local`. Stop existing servers before `agentos db migrate`. The packaged Alembic head is `0004_node_jobs`. [Quick start](docs/quickstart.md) covers the loopback listener, authentication, and demo.

## Verified entry points

- Publish or validate strict JSON and YAML definitions. The bounded compiler preserves previous v1 digests. Submit pinned revisions with idempotency keys. Inspect runs, ordered events and node attempts over authenticated HTTP.
- `agentos demo --profile local` starts its own loopback listener. The two checklist agents and join run in separate committed attempts. Existing terminal runs keep their history.
- [ADR 0004](docs/adr/0004-node-leases.md) documents scoped claims, renewal, expiration, attempts, budgets, branch policies, retries, cancellation and the migration from whole-run transactions. Only the bundled read tool is available. Approvals fail closed.

## Verification

Commands below ran locally with CPython 3.12.16, SQLite 3.55.0 and disposable PostgreSQL 17.12. Run Python commands with `uv run --locked --all-packages`.

| Gate | Result |
| --- | --- |
| `pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` | Exit 0, 25 passed. Real CLI and loopback demo, guarded network, restart, cancellation, upgrade, YAML and graph validation. |
| `python scripts/test_postgres.py --bin <local-bin>` | Exit 0, 9 passed. Same scheduler tests as SQLite, including abrupt child exit, takeover after expiry, stale and duplicate completion, raced join, budget denial and rollback. |
| `ruff check .`, `ruff format --check .`, `mypy packages`, `git diff --check` | Exit 0. Strict type checking covered 24 source files. |

## Open gates and next task

Phase 3 is next. Build typed model adapters and constrained routing with explicit endpoint authorization, usage settlement and local wire fixtures. Keep the default demo offline. Hosted identity, external effects, sandbox and non-Windows compatibility remain gated. See [roadmap](ROADMAP.md) and [threat model](docs/security/threat-model.md).
