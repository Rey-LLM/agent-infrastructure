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

- **Architecture, Governance & Release Readiness**: [ARCHITECTURE.md](ARCHITECTURE.md), [ROADMAP.md](ROADMAP.md), [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md), [RELEASE_READINESS.md](RELEASE_READINESS.md), [CONTRIBUTING.md](CONTRIBUTING.md), [Threat Model](docs/security/threat-model.md)
- **Model Gateway**: [docs/model-gateway.md](docs/model-gateway.md) — opt-in streaming, structured outputs, fallback routes, capability inspection, and SQL budget accounting across 5 provider families.
- **Memory & Session State**: [docs/memory.md](docs/memory.md) — private actor-scoped memory with secret-leakage rejection, TTL/revocation, optimistic session revisions & history, and optional local Qdrant projection.
- **Tool Broker, Plugins & MCP**: [docs/tool-broker.md](docs/tool-broker.md) & [examples/plugin/README.md](examples/plugin/README.md) — fenced tool receipts, trusted read-only Python plugins, and scoped MCP client/server transports (stdio & authenticated loopback Streamable HTTP with tools, resources, prompts, JSON Schema validation, and drift denial).
- **Durable Approvals, Artifacts, Prompt Guards & Sandbox**: [docs/security/approvals.md](docs/security/approvals.md) — durable human-in-the-loop approval gates, approval-gated SHA-256 workspace artifacts (`publish_report`), prompt-injection nonce framing & security spans, and a fail-closed sandbox execution boundary (`/api/v1/sandbox/check`).
- **Evaluations, Tracing & Analytics**: [docs/observability.md](docs/observability.md) — offline evaluation suites with regression comparison, OTLP-compatible structured tracing with secret redaction, and live workspace metrics.
- **Checkpoints, Replay & Scheduling**: [docs/recovery-and-scheduling.md](docs/recovery-and-scheduling.md) — step-level checkpoints with fork/resume, zero-side-effect deterministic offline replay, and interval or 5-field UTC cron schedules with manual trigger.
- **Python SDK & Expanded CLI**: [docs/sdk-and-cli.md](docs/sdk-and-cli.md) — zero-server-dependency `AgentOSClient` / `AsyncAgentOSClient` and full remote CLI commands in `agentos-client`.
- **Local Web Dashboard & Visual DAG Studio**: [docs/dashboard.md](docs/dashboard.md) — opt-in zero-CDN control plane (`--enable-ui`) with drag-and-drop SVG DAG editing, node inspector, live execution graph, trace waterfall, and strict CSP.
- **Deployment & Operations**: [docs/deployment.md](docs/deployment.md) — hosted PostgreSQL + JWT/RBAC mode (`--profile hosted --hosted-config`), verified `agentos db backup`/`restore`, `Dockerfile`, and `docker-compose.yml`.

## Examples

- [examples/release-review/README.md](examples/release-review/README.md) — bundled offline two-agent checklist demo
- [examples/approval-workflow/README.md](examples/approval-workflow/README.md) — end-to-end durable approval, artifact publication, and offline replay
- [examples/sdk-quickstart/README.md](examples/sdk-quickstart/README.md) — Python SDK quickstart (workflows, memory, state, cron schedules, sandbox checks)
- [examples/plugin/README.md](examples/plugin/README.md) — isolated trusted read-only plugin packaging and activation smoke test

AgentOS is licensed under [Apache-2.0](LICENSE).
