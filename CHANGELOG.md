# Changelog

## Unreleased

- Require unique evaluation case IDs and nonempty expectations. Reject mismatched comparisons with HTTP 409. See the [offline regression tutorial](docs/observability.md).
- Restrict CLI token discovery to the local IPv4 loopback root. For hosted use, supply a short-lived credential with `--token-stdin`. The SDK rejects sending tokens over remote plain HTTP.
- Signal workers after committed submissions and approvals, preserve polling recovery, serialize schedule changes and defer full queues. Added a [reproducible local benchmark](docs/performance.md).
- Add explicit PostgreSQL workspace provisioning, reject unconfigured hosted verification keys and unknown tenant claims, and align Compose with the hosted CLI. Hosted serving now requires a fixed port and rejects local-only switches. HS256 keys require at least 32 bytes. See [deployment](docs/deployment.md) before upgrading.
- Load the active dashboard panel on demand, clear token fields, follow submissions, show attempt timelines and incomplete replay reasons, and confirm live forks. Added a local Chrome workflow test and real screenshots.
- Settle terminal checkpoint forks, re-evaluate conditions, bind retries to the source checkpoint and require fresh approval before a new write.
- Report missing memory or tool inputs explicitly during replay. Comparing an active run now returns 409.
- Reject recognizable secrets in additional persisted inputs, redact private key bodies and recheck older trace and approval records on read.
- Frame all memory supplied to the local model gateway as untrusted data.
- Verify a staged SQLite snapshot before replacing a profile. Backup requires a new destination on a filesystem supporting hard links. Restore requires the current packaged schema and local workspace.

## 0.1.0rc1

The repository baseline at `216dc3a` includes the offline checklist workflow, durable orchestration, model gateway, private memory, tool broker, approvals, evaluations, checkpoints, SDK, dashboard and hosted deployment configuration. See [release readiness](RELEASE_READINESS.md) for verification boundaries.
