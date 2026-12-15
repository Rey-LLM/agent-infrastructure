# Development status

## Current phase and Git

Phase 3 gateway verified against local fixtures on Windows x64. Phase 2 was pushed as 60950db. This record accompanies the gateway commit on main. Use `git log -1` and `git status --short --branch` to reconcile the exact checkout.

## Bootstrap and storage

Use `uv python install 3.12.16`, then `uv sync --locked --all-packages --group dev`. On Windows `py -3.13 -m uv` is a tested invocation. Initialize with `uv run --locked --all-packages agentos init --profile local`. Stop existing servers before `agentos db migrate`. The packaged Alembic head is `0005_model_attempts`. [Quick start](docs/quickstart.md) covers the loopback listener, authentication, and demo.

## Verified entry points

- Publish or validate strict JSON and YAML definitions. The bounded compiler preserves previous v1 digests. Submit pinned revisions with idempotency keys. Inspect runs, ordered events and node attempts over authenticated HTTP.
- `agentos demo --profile local` starts its own loopback listener. The two checklist agents and join run in separate committed attempts. Existing terminal runs keep their history.
- [ADR 0004](docs/adr/0004-node-leases.md) documents scoped claims, renewal, expiration, attempts, budgets, branch policies, retries, cancellation and the migration from whole-run transactions. Only the bundled read tool is available. Approvals fail closed.

- Enable the [Model Gateway](docs/model-gateway.md) on the local server with an operator-owned file and explicit flag. Authenticated endpoints cover generation, SSE and scoped request usage. Credentials resolve only at dispatch. Unknown usage holds its reservation.

## Verification

Commands below ran locally with CPython 3.12.16 and 3.13.18, SQLite 3.55.0 and disposable PostgreSQL 17.12. Run Python commands with `uv run --locked --all-packages`.

| Gate | Result |
| --- | --- |
| `pytest -q -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` | Exit 0, 77 passed per Python version, including 52 gateway tests. Real CLI and loopback demo, guarded network, restart, cancellation, upgrade, YAML and graph validation. |
| `python scripts/test_postgres.py --bin <local-bin>` | Exit 0, 14 passed on 3.12.16. Includes concurrent budget reservations, fallback settlement, and interruption. Same scheduler tests as SQLite, including abrupt child exit, takeover after expiry, stale and duplicate completion, raced join, budget denial and rollback. |
| `ruff check .`, `ruff format --check .`, `mypy packages`, `git diff --check` | Exit 0. Strict type checking covered 33 source files. |

## Open gates and next task

Phase 4 starts with persistent workspace state, optimistic writes and offline lexical memory. Five provider families passed synthetic wire tests over local HTTP. Live requests, billing evidence, hosted identity, external effects, sandbox and non-Windows compatibility remain gated. See [roadmap](ROADMAP.md) and [threat model](docs/security/threat-model.md).
