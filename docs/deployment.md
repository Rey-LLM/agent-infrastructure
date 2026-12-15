# Deployment and Operations Guide

AgentOS defaults to a private loopback local profile with SQLite. For shared or hosted deployments, combine PostgreSQL, verified JWT identity, and container isolation.

## Container deployment

Build and run the hardened multi-stage container (`Dockerfile` runs as non-root user `agentos`, UID 10001, with `/health/live` healthcheck):

```console
docker build -t agentos:local .
```

Use `docker-compose.yml` for a PostgreSQL 17 + Qdrant + AgentOS stack with no hardcoded credentials:

```console
export AGENTOS_DB_PASSWORD="<strong-random-password>"
export AGENTOS_AUTH_JWT_SECRET="<strong-jwt-signing-secret>"
docker compose up -d
```

## Hosted JWT identity and RBAC

Hosted deployments verify signed JWTs (`HS256` or `RS256`) via `HostedIdentityConfig` and `JwtAuthenticator`:

- Required claims: `iss`, `aud`, `exp`, `sub`, `workspace_id`, `role`.
- Roles:
  - `viewer`: read-only endpoints (`GET`).
  - `operator`: read, workflow/run/schedule writes, and durable approval decisions.
  - `admin`: full workspace administration.
- Workspace scope is derived exclusively from verified token claims; requests targeting another workspace return `404`.

## Backup and restore runbook

Stop the server before restoring a profile database. Online backups use SQLite's atomic backup API and compute a SHA-256 checksum:

```console
agentos db backup --data-dir <profile> --output backup.sqlite3 --json
agentos db restore --data-dir <profile> --input backup.sqlite3 --sha256 <digest> --json
```

Restores fail closed if the SHA-256 digest does not match or SQLite integrity verification fails.
