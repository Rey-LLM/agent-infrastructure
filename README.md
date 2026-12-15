# AgentOS

Open-source, local-first infrastructure for building, orchestrating, securing, evaluating, and monitoring AI agents.

The offline release-review demo publishes a workflow, runs two deterministic agents and a join, then records the result and events in SQLite. See [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) for verified environments, migration head, and release verification evidence.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the repository root.

```console
uv python install 3.12.16
uv sync --locked --all-packages --group dev
uv run --locked --all-packages agentos init --profile local
uv run --locked --all-packages agentos doctor --profile local
uv run --locked --all-packages agentos demo --profile local
uv run --locked --all-packages agentos serve --profile local --enable-ui --enable-artifacts
```

The API listens on `127.0.0.1:8765`. The local profile uses SQLite without paid provider accounts. Follow the [local quick start](docs/quickstart.md) to inspect readiness, open the API schema, and publish the example workflow.

## Capabilities & Documentation

- **Architecture & Governance**: [ARCHITECTURE.md](ARCHITECTURE.md), [ROADMAP.md](ROADMAP.md), [CONTRIBUTING.md](CONTRIBUTING.md), [Threat Model](docs/security/threat-model.md)
- **Model Gateway**: [docs/model-gateway.md](docs/model-gateway.md) — opt-in streaming, structured outputs, fallback routes, capability inspection, and SQL budget accounting across 5 provider families.
- **Memory & Session State**: [docs/memory.md](docs/memory.md) — private actor-scoped memory with TTL/revocation, optimistic session revisions, and optional local Qdrant projection.
- **Tool Broker, Plugins & MCP**: [docs/tool-broker.md](docs/tool-broker.md) & [examples/plugin/README.md](examples/plugin/README.md) — fenced tool receipts, trusted read-only Python plugins, and scoped MCP client/server transports (stdio & authenticated loopback Streamable HTTP).
- **Durable Approvals, Artifacts & Sandbox**: [docs/security/approvals.md](docs/security/approvals.md) — durable human-in-the-loop approval gates, approval-gated SHA-256 workspace artifacts (`publish_report`), and a fail-closed sandbox execution boundary.
- **Evaluations, Tracing & Analytics**: [docs/observability.md](docs/observability.md) — offline evaluation suites with regression comparison, OTLP-compatible structured tracing, and live workspace metrics.
- **Checkpoints, Replay & Scheduling**: [docs/recovery-and-scheduling.md](docs/recovery-and-scheduling.md) — step-level checkpoints with fork/resume, zero-side-effect deterministic offline replay, and recurring workflow schedules.
- **Python SDK & Expanded CLI**: [docs/sdk-and-cli.md](docs/sdk-and-cli.md) — zero-server-dependency `AgentOSClient` / `AsyncAgentOSClient` and full remote CLI commands in `agentos-client`.
- **Local Web Dashboard & Visual DAG Editor**: [docs/dashboard.md](docs/dashboard.md) — opt-in zero-CDN control plane (`--enable-ui`) under strict CSP.
- **Deployment & Operations**: [docs/deployment.md](docs/deployment.md) — hosted JWT/RBAC verification, verified `agentos db backup`/`restore`, `Dockerfile`, and `docker-compose.yml`.

AgentOS is licensed under [Apache-2.0](LICENSE).
