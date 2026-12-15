# Development status

## Current phase and Git

Phase 1 verified. Phase 2 now includes immutable workflow publication and the offline fixture run. Per-node execution and fenced leases remain open.

Inspected clean `main` initially at `e3af186ecedd812bde510283e8f8ad8b7221895c`. Phase 0, Phase 1, and workflow publication were verified and pushed as `7178d2d`, `bdc7263`, and `92f33ba`. This record is part of the offline fixture execution milestone. The Apache-2.0 license is preserved.

## Available entry points

- `agentos init` creates an owner-only local profile, provisions its bearer credential, and migrates SQLite. `agentos db migrate` can run again against the same profile and retains existing data.
- `agentos doctor` inspects setup and schema. `agentos serve` holds the profile lock and validates its schema before binding to `127.0.0.1`.
- `GET /health/live`, `GET /health/ready`, and `GET /api/v1/openapi.json` are available on loopback. `GET /api/v1/workspaces/local` requires authentication. Workspace scope comes from the local principal. RFC 9457 errors and diagnostics omit request content and credentials.
- Authenticated `POST /api/v1/workflows/{workflow_id}/revisions` publishes a bounded v1 fixture DAG and records its audit entry atomically. A repeated equivalent publish returns the existing version. Retrieve a pinned revision with the corresponding GET route and the digest returned at publication.
- `agentos demo --profile local` uses an initialized profile and starts its own loopback listener. It publishes the bundled workflow, submits a run, and reports findings, cost, and the persisted run ID. Authenticated run, event, and cancel routes expose durable state. Idempotency is scoped by workspace and actor.
- PostgreSQL migrations, scope, concurrent publication, and two-worker contention are verified through the storage adapter. Hosted HTTP requires an implemented and verified identity boundary.

## Bootstrap and migration

Use uv 0.13.15 and `uv python install 3.12.16 3.13.18`. On Windows, `py -3.13 -m uv` is a tested equivalent. Run `uv sync --locked --all-packages --group dev`, then use `uv run --locked --all-packages agentos init --profile local --data-dir <new-directory>`. See [the quick start](docs/quickstart.md) for API requests.

The packaged head is `0003_fixture_runs` for SQLite and PostgreSQL. Stop the local server and run `agentos db migrate` before booting an older profile. SQLite requires the WAL reset fix and a private local filesystem. Both managed interpreters carried SQLite 3.55.0. [ADR 0001](docs/adr/0001-local-first-foundation.md), [ADR 0002](docs/adr/0002-immutable-workflow-revisions.md), [ADR 0003](docs/adr/0003-transactional-fixture-execution.md), and the [threat model](docs/security/threat-model.md) describe the boundaries.

## Verification

| Command | Environment, exit status, and evidence |
| --- | --- |
| `uv lock --check`, `uv sync --locked --all-packages --group dev` | Exit 0 on Windows x64 and CPython 3.12.16 and 3.13.18. The lock resolved 38 packages including development dependencies. |
| `uv run --locked --all-packages ruff check .`, `ruff format --check .`, `mypy packages`, `git diff --check` | Exit 0 on Windows x64. MyPy checked 22 source files. |
| `uv run --offline --locked --all-packages pytest -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"` | Exit 0. 19 passed on Windows with CPython 3.12.16 and 3.13.18. Included two deterministic demo runs with a loopback-only socket guard, durable results and events after restart, conflicting idempotency keys, queued cancellation, rollback and reprocessing, and upgrade from `0001_workspace`. |
| `uv run --offline --locked --all-packages python scripts/test_postgres.py --bin <local-bin>` | Exit 0. Three tests passed on each Python version against disposable PostgreSQL 17.12 clusters. The worker-lock test held one claim transaction open and verified a second worker skipped the run, leaving a single completion event. |
| `uv build --package agentos-client` and `uv build --package agentos-server` | Exit 0. Installed both wheels offline with cached locked dependencies in a clean Python 3.12 environment outside the checkout. Installed `agentos db migrate` reached `0003_fixture_runs`; installed `agentos demo` returned two model calls at USD 0. The Phase 1 wheel check also verified license files and no server libraries in a client-only install. |

## Pending gates

- Linux and macOS compatibility, Docker, hosted HTTP, and isolation remain unverified. The manual, self-hosted CI definition was not dispatched. Validation here ran locally.
- The current worker handles only bounded pure fixture DAGs in a single short SQL transaction. Per-node attempts, fenced leases, clean worker-interruption evidence, and effectful tools remain open.
- Provider integrations, tools, and execution gates are tracked in [ROADMAP.md](ROADMAP.md). No package or image publication was attempted.

## Next executable task

Add durable node jobs and attempt records, with transactional successor enqueue and lease fencing before adding any I/O adapter. Preserve the demo output and event readability. Prove a worker that loses its lease cannot advance a node, and an interrupted worker can be replaced without duplicating committed events on both database targets.
