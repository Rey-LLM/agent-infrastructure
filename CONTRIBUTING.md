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

For UI changes, install the pinned Playwright dependency in `tests/browser` and run the local Chrome end-to-end test:

```console
npm ci --prefix tests/browser --ignore-scripts --no-audit --no-fund
npm test --prefix tests/browser
```

On Windows PowerShell with restricted script execution policy, invoke `npm.cmd` instead of `npm`.

GitHub Actions (`.github/workflows/ci.yml`) runs lint, formatting, mypy, UI syntax validation, and the full offline test suite on `ubuntu-latest` and `windows-latest` across Python 3.12 and 3.13, plus a disposable PostgreSQL service lane on `ubuntu-latest`. A Linux Docker job runs `bash scripts/test_compose.sh` from the repository root. To reproduce, use a disposable Docker Engine host with Compose, OpenSSL, curl and port 8765 free. The script generates temporary credentials and cleans up its unique project and database volume. An optional manual `workflow_dispatch` job also targets a self-hosted Windows x64 runner labeled `agentos-foundation`.

Please follow the [community conduct](CODE_OF_CONDUCT.md) guidelines and report security vulnerabilities privately under [SECURITY.md](SECURITY.md).
