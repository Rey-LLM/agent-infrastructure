# Changelog

## Unreleased

- Reject recognizable secrets in additional persisted inputs, redact private key bodies and recheck older trace and approval records on read.
- Frame all memory supplied to the local model gateway as untrusted data.
- Verify a staged SQLite snapshot before replacing a profile. Backup requires a new destination on a filesystem supporting hard links. Restore requires the current packaged schema and local workspace.

## 0.1.0rc1

The repository baseline at `216dc3a` includes the offline checklist workflow, durable orchestration, model gateway, private memory, tool broker, approvals, evaluations, checkpoints, SDK, dashboard and hosted deployment configuration. See [release readiness](RELEASE_READINESS.md) for verification boundaries.
