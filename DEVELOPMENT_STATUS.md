# Development status

## Current phase

Phase 0 baseline and architecture verified. Phase 1 starts with the local API foundation.

## Git baseline

Inspected `main` at `e3af186ecedd812bde510283e8f8ad8b7221895c`, clean and matching `origin/main`. Tracked files were `.gitignore`, `LICENSE`, and `README.md`. No applicable `AGENTS.md`, `AGENTS.override.md`, status file, or CI existed. Apache-2.0 remains in `LICENSE`. This record belongs to the milestone commit that contains it.

## Tooling and verification

| Command or check | Environment and result |
| --- | --- |
| `git status --short --branch`, `git rev-parse --show-toplevel`, `git rev-parse --verify HEAD`, `git ls-files`, `git diff --check` | Passed on Windows x64 with Git 2.53.0. Clean checkout at the baseline above. |
| `git ls-remote --exit-code origin refs/heads/main` | Exit 0. The authorized GitHub upstream matched the local baseline. |
| `py -3.12 --version`, `py -3.13 --version`, `py -3.13 -m uv --version` | Exit 0. Preinstalled 3.12.10 and 3.13.12. Installed uv 0.13.15 through the local Python launcher. |
| `py -3.13 -m uv python install 3.12.16 3.13.18` and `import sqlite3; print(sqlite3.sqlite_version)` on each managed interpreter | Exit 0. Both managed builds report SQLite 3.55.0. The preinstalled builds report 3.49.1 and 3.50.4. |
| `node --version`, `npm --version` | Exit 0. Node 26.15.0 and npm 11.21.3. Frontend compatibility awaits the web package. |
| `docker compose version`, `psql --version` | Unavailable on PATH. PostgreSQL service verification requires a disposable local instance. Docker and Linux executor verification remain pending. |
| Package availability | PyPI lists Python 3.12/3.13-compatible artifacts for the proposed foundation packages. Exact compatibility, lock, wheel installation, and runtime checks belong to Phase 1. |

## Entry points and storage

Architecture, [ADR 0001](docs/adr/0001-local-first-foundation.md), and the [threat model](docs/security/threat-model.md) are available. Runtime commands, profile setup, and a migration head arrive in Phase 1.

## Next executable task

Add the locked Python workspace, runtime and client entry points, protected loopback profile, portable initial migration, and tests. Acceptance is a fresh migrate/serve/inspect/restart loop with health, OpenAPI, and an authenticated workspace read, plus a disposable PostgreSQL migration check. Run all verification locally.
