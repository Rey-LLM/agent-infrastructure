# Free & Local Model Gateway Example

This example connects AgentOS workflows to local **Ollama** and **llama.cpp** (`llama-server`) backends with zero API credits and a hard `$0` budget cap (`max_cost_nanos: 0`).

## Option A: One-command self-contained demo (zero setup required)

Run the standalone script below to launch a temporary local mock Ollama + `llama.cpp` server and a disposable AgentOS profile, exercising presets, loopback discovery, all four routing modes (including unknown-pricing rejection), token preflight, automatic `429 Retry-After` fallback during a real workflow run, SQL analytics, and safe offline replay:

```console
uv run --locked --all-packages python examples/free-gateway/demo_local_gateway.py
```

## Option B: Connect your own local Ollama or llama.cpp server

1. Copy `gateway.example.json` into your private AgentOS profile directory as `gateway.json` (on POSIX set mode `0600`; on Windows place it inside the initialized owner-only profile folder) and edit `model` to match a model loaded in Ollama (`127.0.0.1:11434`) or `llama-server` (`127.0.0.1:8080`).
2. Start AgentOS with the Model Gateway and Dashboard enabled:

```console
uv run --locked --all-packages agentos serve --profile local --enable-gateway --enable-ui
```

3. Discover local models, inspect the dry-run routing explanation (zero calls, zero cost), and check token estimates before running the workflow:

```console
uv run --locked --all-packages agentos models presets
uv run --locked --all-packages agentos models discover
uv run --locked --all-packages agentos models explain free-review --mode free_only
uv run --locked --all-packages agentos models estimate --prompt "Verify migration and compatibility" --route free-review
```

4. Publish and run `workflow.json` through the Free & Budget Model Gateway, then inspect `agentos models analytics` and `agentos runs diagnose <run_id>`:

```console
uv run --locked --all-packages agentos workflows publish free-gateway-review examples/free-gateway/workflow.json
uv run --locked --all-packages agentos runs submit free-gateway-review <revision> --wait
uv run --locked --all-packages agentos models analytics
```

To add a free-tier public provider (such as OpenRouter `:free`, Groq, or Gemini free tier) as a fallback, review `agentos models presets`, change the route's `classification` to `"public"`, export the `AGENTOS_KEY_*` environment variable, and verify the provider's terms, rate limits, and data retention policy before enabling it. Unknown pricing (`price: null`) is never treated as free.
