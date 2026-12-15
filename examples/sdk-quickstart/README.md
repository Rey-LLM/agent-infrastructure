# Python SDK quickstart example

Exercises `AgentOSClient` (from `agentos-client`, which depends only on Pydantic) against a running local AgentOS server: private memory, optimistic session state, workflow publication and execution, 5-field cron scheduling, fail-closed sandbox dry-run checking, and workspace metrics.

```console
uv run --locked --all-packages agentos serve --profile local --port 8765
uv run --locked --all-packages python examples/sdk-quickstart/quickstart.py --port 8765
```
