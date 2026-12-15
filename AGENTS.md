# AgentOS repository guidance

- Start with [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md), inspect Git, and verify the nearest gate before extending it.
- Use the local commands in [CONTRIBUTING.md](CONTRIBUTING.md). Run service checks against disposable databases. Keep secrets, credentials, and generated test output out of Git.
- Use the existing application and persistence boundaries in [ARCHITECTURE.md](ARCHITECTURE.md). Update the threat model before enabling a new trust boundary.
- Keep the status record current with reproducible validation, observed limitations, migration head, and the next executable task.
