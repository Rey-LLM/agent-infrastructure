# AgentOS

Open-source, local-first infrastructure for building, orchestrating, securing, evaluating, and monitoring AI agents.

The current development milestone provides a CLI, a loopback HTTP API, an authenticated workspace read, and portable database migrations. See [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) for verified environments and upcoming capabilities.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the repository root.

```console
uv python install 3.12.16
uv sync --locked --all-packages --group dev
uv run --locked --all-packages agentos init --profile local
uv run --locked --all-packages agentos doctor --profile local
uv run --locked --all-packages agentos serve --profile local
```

The API listens on `127.0.0.1:8765`. The [local quick start](docs/quickstart.md) shows how to inspect readiness, OpenAPI, and the protected workspace resource. The local profile uses SQLite and does not require a paid provider account.

See [architecture](ARCHITECTURE.md), [contributing](CONTRIBUTING.md), and the [roadmap](ROADMAP.md). AgentOS is licensed under [Apache-2.0](LICENSE).
