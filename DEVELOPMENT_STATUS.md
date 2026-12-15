# Development status

## Current phase and Git

Phase 1 verified. The first Phase 2 slice verifies typed, immutable workflow publication. Run admission and execution are the next slice.

Inspected clean `main` initially at `e3af186ecedd812bde510283e8f8ad8b7221895c`. Phase 0 and Phase 1 were verified and pushed as `7178d2d` and `bdc7263`. This record is part of the workflow publication milestone. The Apache-2.0 license is preserved.

## Available entry points

- `agentos init` creates an owner-only local profile, provisions its bearer credential, and migrates SQLite. `agentos db migrate` can run again against the same profile and retains existing data.
- `agentos doctor` inspects setup and schema. `agentos serve` holds the profile lock and validates its schema before binding to `127.0.0.1`.
- `GET /health/live`, `GET /health/ready`, and `GET /api/v1/openapi.json` are available on loopback. `GET /api/v1/workspaces/local` requires authentication. Workspace scope comes from the local principal. RFC 9457 errors and diagnostics omit request content and credentials.
- Authenticated `POST /api/v1/workflows/{workflow_id}/revisions` publishes a bounded v1 fixture DAG and records its audit entry atomically. A repeated equivalent publish returns the existing version. Retrieve a pinned revision with the corresponding GET route and the digest returned at publication.
- The PostgreSQL adapter, migrations, scoped reads, and concurrent publication are verified using a disposable service lane. Hosted HTTP requires an implemented and verified identity boundary.

## Bootstrap and migration

Use uv 0.13.15 and `uv python install 3.12.16 3.13.18`. On Windows, `py -3.13 -m uv` is a tested equivalent. Run `uv sync --locked --all-packages --group dev`, then use `uv run --locked --all-packages agentos init --profile local --data-dir <new-directory>`. See [the quick start](docs/quickstart.md) for API requests.

The packaged head is `0002_workflow_revisions` for SQLite and PostgreSQL. Stop the local server and run `agentos db migrate` before booting a profile at `0001_workspace`. SQLite requires the WAL reset fix and a private local filesystem. Both managed interpreters carried SQLite 3.55.0. [ADR 0001](docs/adr/0001-local-first-foundation.md), [ADR 0002](docs/adr/0002-immutable-workflow-revisions.md), and the [threat model](docs/security/threat-model.md) describe the boundaries.

## Verification

| Command | Environment, exit status, and evidence |
| --- | --- |
| `uv lock --check`, `uv sync --locked --all-packages --group dev` | Exit 0 on Windows x64 and CPython 3.12.16 and 3.13.18. The lock resolved 38 packages including development dependencies. |
| `uv run --locked --all-packages ruff check .`, `ruff format --check .`, `mypy packages`, `git diff --check` | Exit 0 on Windows x64. MyPy checked 16 source files. |
| `uv run --offline --locked --all-packages pytest -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` | Exit 0. 17 passed on each Windows CPython version. Covered bounded invalid requests, concurrent publication, same-spec deduplication, changed revisions, audit, restart, and a real upgrade preserving data and the credential from `0001_workspace`. The foundation HTTP checks also passed. |
| `uv run --offline --locked --all-packages python scripts/test_postgres.py --bin <local-bin>` | Exit 0. Two integration tests passed on each Windows CPython version against fresh PostgreSQL 17.12 clusters on loopback. Verified migration, connectivity, scoped reads, concurrent deduplication, and one durable audit per revision. |
| `uv build --package agentos-client` and `uv build --package agentos-server` | Exit 0 at Phase 1. A clean 0.1.0a1 wheel install verified license files, isolated client dependencies, packaged migrations, and the installed CLI. An initial offline resolution attempt lacked registry metadata. The install using locked constraints and index access succeeded. |

## Pending gates

- Linux and macOS compatibility, Docker, hosted HTTP, and isolation remain unverified. The manual, self-hosted CI definition was not dispatched. Validation here ran locally.
- Provider integrations, tools, and execution gates are tracked in [ROADMAP.md](ROADMAP.md). No package or image publication was attempted.

## Next executable task

Admit runs against pinned workflow revisions and persist their queued state and first event in one transaction. Add a durable fixture worker, a bounded result and event read path, and `agentos demo --profile local` over the real HTTP entry point. Verify identical outputs and retained history after restarting the local server. Keep hosted HTTP and external tools gated.
