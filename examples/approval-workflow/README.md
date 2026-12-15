# Approval-gated release workflow example

This example demonstrates the complete AgentOS reference journey: two deterministic checklist agents, a bounded join, a durable human-in-the-loop approval gate, an approval-gated `publish_report` artifact write, and zero-side-effect deterministic offline replay.

## Run locally

1. Initialize and start AgentOS with artifact publishing (and optional dashboard) enabled:

```console
uv run --locked --all-packages agentos init --profile local
uv run --locked --all-packages agentos serve --profile local --enable-artifacts --enable-ui --port 8765
```

2. In a second terminal, run the example script:

```console
uv run --locked --all-packages python examples/approval-workflow/run_example.py --port 8765
```
