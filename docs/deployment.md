# Deployment and operations

The default [local profile](quickstart.md) requires only SQLite. Hosted mode uses a provisioned PostgreSQL database, a fixed port and a trusted issuer. The web studio, local plugins, profile gateway and MCP switches are local-only.

## Start a hosted instance on loopback

Use an isolated PostgreSQL database. Provide `AGENTOS_DATABASE_URL` through a secret manager as a SQLAlchemy `postgresql+asyncpg` URL with percent-encoded credentials. Take a backup before upgrading an existing database. Stop writers and run migrations under a role with schema privileges. Replace the sample issuer in [hosted-auth.json](../deploy/hosted-auth.json) in a private copy. Set its `secret_env` variable to a fresh HS256 key of at least 32 random bytes or the public verification key of your RS256 issuer. Never put a signing key in the JSON file.

```console
agentos db migrate --profile hosted --workspace-id review --json
agentos serve --profile hosted --hosted-config /secure/hosted-auth.json --port 8765
```

Migration upgrades to the packaged head and creates the named workspace if absent. Repeating the command preserves its data. The server checks the schema and the verification key before starting. Check `http://127.0.0.1:8765/health/ready`. Readiness does not authenticate a particular tenant. Obtain a short-lived token from your issuer and check `GET /api/v1/workspaces/review` with an Authorization bearer header. Omit credentials to verify HTTP 401.

- The issuer must sign `iss`, `aud`, `exp`, `sub`, `workspace_id` and `role`. Actor and workspace IDs use 1–64 lowercase ASCII letters, digits, hyphens or underscores.
- A viewer can read. An operator can also change workflows, run them and decide approvals. An admin can also request a memory index rebuild.
- A signed claim for an unprovisioned workspace returns 404. The Host header must match an exact entry in `allowed_hosts`. Proxy forwarding headers are rejected.
- Use a least-privilege runtime database role, a distinct migration role and encrypted connections for shared deployments. No public ingress configuration is provided.

## Compose evaluation recipe

The Compose example runs PostgreSQL and the hosted API. It shares a privileged database role and is for an isolated local evaluation only. Compose 5.8.1 validated the setup profile on Windows. The Docker build context now includes both package READMEs required by the build backend. A clean install from the allow-listed sources passed on Windows. Linux wheel resolution passed for x86-64 and ARM64. [Ubuntu CI](https://github.com/Rey-LLM/agent-infrastructure/actions/runs/49784182716) built the images and checked startup and restart on Docker Engine. To reproduce with disposable credentials and automatic project-volume cleanup, run `bash scripts/test_compose.sh` from the repository root on a disposable Docker host with port 8765 free. The script also verifies the read-only root, UID 10001 and workspace access with a short-lived JWT.

Use a fresh Compose project and disposable volume. Supply a new URL-safe hexadecimal `AGENTOS_DB_PASSWORD` and an independent random `AGENTOS_AUTH_JWT_SECRET` of at least 32 bytes outside the repository. Keep the default database name and user or use simple alphanumeric identifiers. Review the mounted identity example before use. The sample issuer under `.invalid` is a placeholder. Environment variables can be read by Docker administrators. Do not publish rendered Compose configurations.

```console
docker compose -p agentos-review --profile setup config --quiet
docker compose -p agentos-review --profile setup build
docker compose -p agentos-review --profile setup run --rm migrate
docker compose -p agentos-review up -d --wait agentos
docker compose -p agentos-review ps
curl -fsS http://127.0.0.1:8765/health/ready
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/api/v1/runs
docker compose -p agentos-review restart agentos
docker compose -p agentos-review up -d --wait agentos
curl -fsS http://127.0.0.1:8765/health/ready
docker compose -p agentos-review down
```

In a POSIX shell, expect both readiness requests to succeed and the unauthenticated runs request to return 401. Save the results and image IDs before removing the evaluation stack. Do not record secret values.

Only the published API port binds to host loopback. The listener inside the isolated network accepts container traffic. A separate migration job initializes the default `review` workspace and receives no JWT secret. No Qdrant process is required for the default SQL memory path. The image runs as UID 10001. Starting the image with no command prints help. Stopping Compose preserves the database volume. The SQLite backup commands below do not cover PostgreSQL.

## Backup and restore runbook

Stop the server for either CLI command. Choose a new file in a private directory on a filesystem supporting hard links. Keep the digest separately. Backup uses SQLite's snapshot API.

```console
agentos db backup --data-dir <profile> --output backup.sqlite3 --json
agentos db restore --data-dir <profile> --input backup.sqlite3 --sha256 <digest> --json
```

Restore requires an initialized profile, a standalone snapshot with the packaged migration head and its original trusted digest. Verification covers staged bytes, database integrity, required tables, columns, references and local workspace before replacement. Close other readers if the current WAL cannot be checkpointed. For an older backup, restore to a separate profile using its original version and migrate the copy before backing it up again.
