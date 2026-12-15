# Development status

## Current phase and Git

Phase 1 local API and storage foundation verified. Phase 2 begins with typed immutable workflow definitions.

Inspected clean `main` initially at `e3af186ecedd812bde510283e8f8ad8b7221895c`. The Phase 0 baseline and architecture were verified and pushed as `7178d2dc4523ea27a241a6b93573b382117bfe59`. This record is part of the Phase 1 milestone commit. The Apache-2.0 license is preserved.

## Available entry points

- `agentos init` creates an owner-only local profile, provisions its bearer credential, and migrates SQLite. `agentos db migrate` can run again against the same profile and retains existing data.
- `agentos doctor` inspects setup and schema. `agentos serve` holds the profile lock and validates its schema before binding to `127.0.0.1`.
- `GET /health/live`, `GET /health/ready`, and `GET /api/v1/openapi.json` are available on loopback. `GET /api/v1/workspaces/local` requires authentication. Workspace scope comes from the local principal. RFC 9457 errors and diagnostics omit request content and credentials.
- The PostgreSQL adapter and migration are verified using a disposable service lane. Hosted HTTP requires an implemented and verified identity boundary.

## Bootstrap and migration

Use uv 0.13.15 and `uv python install 3.12.16 3.13.18`. On Windows, `py -3.13 -m uv` is a tested equivalent. Run `uv sync --locked --all-packages --group dev`, then use `uv run --locked --all-packages agentos init --profile local --data-dir <new-directory>`. See [the quick start](docs/quickstart.md) for API requests.

The packaged head is `0001_workspace` for SQLite and PostgreSQL. SQLite requires the WAL reset fix and a private local filesystem. Both managed interpreters carried SQLite 3.55.0. Local HTTP supports IPv4 loopback, strict Host and Origin, and an owner-only bearer credential. [ADR 0001](docs/adr/0001-local-first-foundation.md) and the [threat model](docs/security/threat-model.md) describe the boundary.

## Verification

| Command | Environment, exit status, and evidence |
| --- | --- |
| `uv lock --check`, `uv sync --locked --all-packages --group dev` | Exit 0 on Windows x64 and CPython 3.12.16 and 3.13.18. The lock resolved 38 packages including development dependencies. |
| `uv run --locked --all-packages ruff check .`, `ruff format --check .`, `mypy packages`, `git diff --check` | Exit 0 on Windows x64. MyPy checked 12 source files. |
| `uv run --offline --locked --all-packages pytest -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` and the focused `foundation and not requires_services` lane | Exit 0. 14 passed on each Windows CPython version. Exercised a real listener, bootstrap, auth, cross-workspace denial, redaction, exclusive ownership, readiness failure, migration, and retained data after restart. |
| `uv run --offline --locked --all-packages python scripts/test_postgres.py --bin <local-bin>` | Exit 0. One integration test passed on each Windows CPython version against fresh PostgreSQL 17.12 clusters on loopback. The runner stopped each database. Verified migration, real connectivity, retained rows on reconnect, and scoped reads. |
| `uv build --package agentos-client` and `uv build --package agentos-server` | Exit 0. Built and installed both 0.1.0a1 wheels outside the checkout using locked dependency constraints. Verified license files, no server dependencies in a client-only install, packaged Alembic resources, and successful `agentos db migrate` and `agentos doctor`. An initial offline dependency-resolution attempt lacked cached registry metadata. A registry-backed install succeeded. |
| Local CLI `init`, `doctor`, and `db migrate` with temporary data | Exit 0. JSON reported `ready`, SQLite 3.55.0, and migration head `0001_workspace`. |

## Pending gates

- Linux and macOS compatibility, Docker, hosted HTTP, and isolation remain unverified. The manual, self-hosted CI definition was not dispatched. Validation here ran locally.
- Provider integrations, tools, and execution gates are tracked in [ROADMAP.md](ROADMAP.md). No package or image publication was attempted.

## Next executable task

Add a strict versioned workflow contract, bounded DAG compiler, and workspace-scoped immutable revisions. Acceptance is a valid fixture graph published and retrieved through the authenticated HTTP API, with invalid topology rejected and published content retained after restart. Use the verified database and HTTP boundaries from Phase 1.
