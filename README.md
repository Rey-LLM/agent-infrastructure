# AgentOS

Open-source, local-first infrastructure for building, orchestrating, securing, evaluating, and monitoring AI agents.

The offline release-review demo publishes a workflow, runs two deterministic agents and a join, then records the result and events in SQLite. See [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) for verified environments and upcoming capabilities.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the repository root.

```console
uv python install 3.12.16
uv sync --locked --all-packages --group dev
uv run --locked --all-packages agentos init --profile local
uv run --locked --all-packages agentos doctor --profile local
uv run --locked --all-packages agentos demo --profile local
uv run --locked --all-packages agentos serve --profile local
```

The API listens on `127.0.0.1:8765`. The local profile uses SQLite without paid provider accounts. Follow the [local quick start](docs/quickstart.md) to inspect readiness, open the API schema, and publish the example workflow.

See [architecture](ARCHITECTURE.md), [contributing](CONTRIBUTING.md), and the [roadmap](ROADMAP.md). AgentOS is licensed under [Apache-2.0](LICENSE).

The [Model Gateway](docs/model-gateway.md) supports opt-in streaming and structured generation over explicitly configured model routes. The local demo runs independently of provider configuration.

[Memory and session state](docs/memory.md) support private records, revision checks, offline retrieval and optional indexing in a dedicated local Qdrant instance.

The [native tool broker](docs/tool-broker.md) records fenced operation receipts and supports a deduplicated local marker for testing worker recovery. See the [trusted plugin example](examples/plugin/README.md) for an isolated installation and activation check.
