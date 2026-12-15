# Contributing

Start with [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) and use a disposable profile for development tests. The repository uses uv and pins the default development interpreter in `.python-version`. On Windows, `py -3.13 -m uv` works when uv is installed for that interpreter and its executable is off PATH.

```console
uv python install 3.12.16 3.13.18
uv sync --locked --all-packages --group dev
uv run --locked --all-packages ruff check .
uv run --locked --all-packages ruff format --check .
uv run --locked --all-packages mypy packages
uv run --locked --all-packages pytest -m "not requires_services and not requires_live_provider and not requires_sandbox and not benchmark"
git diff --check
```

The PostgreSQL lane needs local `initdb`, `pg_ctl`, and `createdb` and a non-root operator where PostgreSQL requires one. The runner creates a fresh authenticated loopback cluster, runs the service tests, stops it, and removes its temporary directory. Pass `--bin` when those programs are off PATH.

```console
uv run --locked --all-packages python scripts/test_postgres.py
```

Set `AGENTOS_TEST_QDRANT_BIN` to an absolute local Qdrant executable path before running the PostgreSQL script for the full memory lane. The tests launch dedicated processes on temporary loopback ports with telemetry disabled. Without the executable the vector service checks skip. Run `uv run --locked --all-packages pytest -m "memory_state and not requires_services"` for the offline subset.

Use immutable migration revisions and test upgrading existing data. Keep versioned DTOs in the client, database objects in the server, and credentials out of tests and tracked data. Describe changes and the exact verification evidence in your contribution. Refresh `uv.lock` when dependencies change and review the resolved versions and licenses.

The optional Actions workflow is manual and targets only a self-hosted Windows x64 runner labeled `agentos-foundation`. Provision uv and the PostgreSQL programs on its PATH, and allow the runner to create temporary profiles and bind loopback before dispatching it. Run automatic checks locally with the commands above.
