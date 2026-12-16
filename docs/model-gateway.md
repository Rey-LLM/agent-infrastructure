# AgentOS Model Gateway

The local server offers an opt-in, authenticated generation API. Release-review steps use the offline checklist unless their workflow explicitly selects a model route. Production credentials and paid traffic are unnecessary for the test lanes.

## Check a local installation

Run `agentos doctor --gateway` after saving the private configuration. This checks file permissions, syntax and routing without contacting a model or validating live credentials. Add `--json` for counts without endpoint or key names. Start `agentos serve --enable-gateway` and run `agentos models discover --require-local` in a second terminal. It returns a nonzero exit status if no configured local model is listed. Discovery leaves budgets untouched. A catalog match cannot establish structured output support.

For OpenAI-compatible servers, use the full loopback chat completions URL. For example, `http://127.0.0.1:1234/v1/chat/completions` probes `/v1/models`. A path prefix before `/chat/completions` is preserved for discovery. Choose the exact configured model ID. For Ollama, an omitted tag can match `:latest`. The first 100 displayable IDs are returned and the full byte-limited catalog is checked for the configured ID.

For slow local cold starts, choose a route `timeout_seconds` from 1 to 120. Local reads use the remaining route deadline. The workflow step allows at least 35 seconds and up to five seconds beyond a longer route deadline. Timeouts with uncertain delivery can retain the reservation.

## Configure a local model

Start with the [local profile](quickstart.md). Put the following JSON in `gateway.json` inside its private directory. On Windows, create the file there to inherit its owner-only ACL. Change the model field to an installed Ollama model. Start the local model service separately.

```json
{
  "providers": {
    "desktop": {
      "family": "ollama",
      "model": "local-model",
      "context_tokens": 4096,
      "tools": true,
      "structured": true,
      "price": {"version": "local", "input_nanos": 0, "output_nanos": 0}
    }
  },
  "routes": {"review": {"candidates": ["desktop"]}},
  "max_calls": 100,
  "max_tokens": 100000,
  "max_cost_nanos": 0
}
```

Start the gateway with `uv run --locked --all-packages agentos serve --profile local --enable-gateway`. Supply the same `--data-dir` used at initialization. Reload settings by restarting the server. The default server omits all model routes. Use the private bearer credential from the quick start.

```powershell
$base = 'http://127.0.0.1:8765/api/v1/models'
$headers = @{ Authorization = 'Bearer ' + (Get-Content (Join-Path $profileDir 'local.token') -Raw).Trim() }
$body = @{route='review'; prompt='Return the word ready'; max_output_tokens=32} | ConvertTo-Json
$reply = Invoke-WebRequest -Uri "$base/generate" -Method Post -ContentType application/json -Headers $headers -Body $body
$reply.Content
$requestId = $reply.Headers['X-Request-ID'][0]
Invoke-RestMethod "$base/usage/$requestId" -Headers $headers
Remove-Variable headers
```

## Inspect a route and its budget

With the gateway enabled, authenticated GET `/api/v1/models/routes` returns each route's classification, deadline and ordered candidates, including any repeated candidates. Each candidate reports its alias, configured model, wire protocol, locality, feature flags, context size and optional price revision and rates. Endpoint URLs and credential references stay private. This catalog describes operator configuration. It does not contact providers or establish live availability.

GET `/api/v1/models/budget` reports charged and remaining calls, tokens and nanodollars for the current workspace. Charges include in-flight holds (`reserved_calls`) and unsettled usage (`unknown_calls`). A crashed worker can leave a reservation outstanding. A null `charged_nanos` means at least one historical attempt lacks pricing. A null `remaining_nanos` with `cost_capped: false` means no monetary cap is active. With a cap, an unknown balance blocks new charges. Calls and tokens remain limited independently.

The snapshot can change immediately under concurrency. Dispatch makes the same check under the workspace lock. For example, an otherwise empty 10,000-token budget admits two concurrent 4096-token window reservations. A third must wait for settlement or receive `budget_exhausted`.

## Provider capability matrix

These are supported wire shapes exercised by local HTTP fixtures and parser tests. Individual deployed models may implement fewer capabilities. Configure `streaming` (default true), `tools` and `structured` (default false) for each model. Live provider smoke results are pending.

| Family | Wire API | Authentication | Native stream and structured format |
| --- | --- | --- | --- |
| `openai` | [Responses](https://developers.openai.com/api/docs/guides/streaming-responses) | Bearer | SSE, text format JSON Schema, store disabled |
| `anthropic` | [Messages](https://platform.claude.com/docs/en/build-with-claude/streaming) | x-api-key, version 2023-06-01 | SSE, [output_config.format](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) |
| `gemini` | [GenerateContent](https://ai.google.dev/api/generate-content) v1beta | x-goog-api-key | SSE streamGenerateContent, responseJsonSchema |
| `ollama` | [Local chat](https://docs.ollama.com/api/chat) | Loopback | NDJSON, format object |
| `llama_cpp` | Local `llama-server` Chat Completions | Loopback | SSE with usage, response_format, `/health` + `/v1/models` discovery |
| `compatible` | [Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) | Bearer on HTTPS (or loopback HTTP) | SSE with usage, response_format |

OpenAI, Anthropic and Gemini use fixed official API hosts. For `compatible`, set `endpoint` to an exact HTTPS chat-completions URL on a public DNS host, or an unauthenticated HTTP URL on literal 127.0.0.1 with an explicit port. Local Ollama defaults to port 11434 and path `/api/chat`; local `llama_cpp` defaults to port 8080 and path `/v1/chat/completions`. Both `ollama` and `llama_cpp` are restricted to literal `127.0.0.1`. Public endpoints require `secret_env` naming an operator-supplied environment variable prefixed `AGENTOS_KEY_`. Use a unique reference for each endpoint. Never put a credential in the file or URL.

## Free & Budget routing modes

Each route supports a `default_mode`, and callers can narrow selection per request with `routing_mode` and optional `max_cost_nanos`:

- **`configured`** (default): evaluates authorized candidates in exact operator order.
- **`free_only`**: admits **only** candidates with explicit zero pricing (`price.input_nanos == 0` and `price.output_nanos == 0`) that are either loopback local (`local: true`) or explicitly marked `tier: "free"`. **Unknown pricing (`price: null`) is never treated as free** and is rejected with `unpriced_not_free`. Paid candidates are rejected with `paid_denied_in_free_mode`. Local zero-cost models are ranked ahead of free-tier public endpoints.
- **`local_only`**: admits only literal `127.0.0.1` providers and rejects any non-loopback candidate (`non_local_denied`).
- **`budget_controlled`**: rejects unpriced candidates (`unpriced_route`), enforces any per-request `max_cost_nanos` ceiling (`request_budget_exceeded`) alongside the workspace SQL budget, and ranks candidates from lowest worst-case estimated request cost to highest.
- **`quality_first`**: ranks eligible candidates by explicit `quality_tier` (`high` > `standard` > `economy`), then context window, while still honoring classification, capability, rate-limit, and SQL budget checks.

Routing modes never bypass route `classification` (`local` vs `public`) or operator approval in `gateway.json`. Inspect curated local, free-tier, and budget templates via `GET /api/v1/models/presets` (zero embedded credentials; verify each provider's current ToS, rate limits, and data retention policy before enabling public routes).

## Transparent routing explanations, discovery, health & analytics

- **Dry-run explanation**: `POST /api/v1/models/explain` returns a `RoutingExplanation` without contacting any provider or consuming budget, showing the selected candidate, fallback chain, estimated worst-case nanodollar cost, and exact skip reason for every excluded candidate. Live responses also include `ModelResult.routing`.
- **Rate-limit & availability monitoring**: `GET /api/v1/models/health` reports per-provider circuit state (`healthy`, `degraded`, `rate_limited`, `circuit_open`), consecutive failures, `rate_limit_hits`, active `Retry-After` or configured `rpm_limit` cooldown seconds, and recent 60-second RPM. HTTP 429 can specify ASCII seconds or an HTTP date, bounded to 300 seconds. Each gateway instance reserves a request slot and estimated input plus requested maximum output against its provider's rolling 60-second `rpm_limit` and `tpm_limit` before SQL admission. Known usage replaces that estimate. A request larger than the TPM limit can never fit. Multiple processes do not share these counters. The SQL workspace cap remains shared.
- **Safe loopback capability discovery**: `POST /api/v1/models/discover` probes only configured literal `127.0.0.1` endpoints (`ollama` `/api/tags`, `llama_cpp` `/health` + `/v1/models`, loopback `compatible` `/v1/models`) to check reachability and loaded model names. Remote public providers return `status: "skipped_remote"` and are never contacted.
- **Cost & usage analytics**: `GET /api/v1/models/analytics` aggregates workspace-scoped requests, fallback counts, rate-limit events, tokens, exact nanodollars, decimal USD, and average latency grouped by provider/model and route from the SQL `model_attempts` ledger.

## Connecting AgentOS workflows to the Model Gateway

Workflow `fixture_agent` nodes remain 100% offline and deterministic by default (`ChecklistModel`). To opt an agent node into the Free & Budget Model Gateway, set `model_route` (and optional `routing_mode`) on the node:

```json
{
  "kind": "fixture_agent",
  "id": "gw-reviewer",
  "required_terms": ["migration", "rollback"],
  "model_route": "free-review",
  "routing_mode": "free_only"
}
```

When the server runs with `--enable-gateway`, the worker frames the step's notes/memory as untrusted data, calls `ModelGateway.generate()` with a strict structured-output boolean schema, enforces workspace budgets and automatic fallback, and records a sanitized `gateway:<route>` trace span. Without `--enable-gateway`, such steps fail closed with `gateway_unavailable`. Offline replay marks gateway-backed steps as `incomplete` (`uncaptured_model_output`) without making outbound provider calls.

The operator must authorize a public route with `"classification": "public"` and the caller must specify the same classification. A local route can only include local endpoints. The server forwards the request content, schemas, and supplied tool interactions to an authorized provider. Check the selected provider's retention settings before enabling it. AgentOS does not retain raw request and response bodies in its usage ledger.

## Streaming and tools

POST the same request to `/api/v1/models/stream`. SSE data records carry JSON with type `delta`, `completed`, or `error`. Before delivery starts, errors use RFC 9457. A terminal completion contains the assembled result and usage. Treat a missing completion as interrupted. Structured JSON and tool calls are returned after validation.

A request can add `"output": {"fields":{"ready":"boolean"}}` for structured output, or a tool declaration such as the following.

```json
{
  "route": "review",
  "prompt": "Look up Rome",
  "tools": [{
    "name": "lookup",
    "description": "Read a city record",
    "parameters": {"fields":{"city":"string"}}
  }]
}
```

The portable schema subset supports required string, number, integer and boolean properties with no extras. Tool proposals remain data. A caller that has obtained authorized tool results may submit the prompt and tool declarations with `continuation.provider` set to the original provider alias and `continuation.exchanges` set to a list of paired `call` objects and string `output` values. Retain each returned call ID and signature. Continuations stay pinned. This endpoint supports one paired tool round per request. Models requiring other opaque reasoning items need a dedicated continuation adapter.

## Accounting and failure behavior

- Each route specifies up to four ordered attempts, including repeated names for explicit retries, and a shared time limit of 1–120 seconds. Only connection failures and explicit 429/503 rejections permit another attempt before visible output. Authorization failures, refusals, timeouts, partial delivery, and tool proposals end the route. Three retryable failures open a per-process circuit for 30 seconds. One probe tests recovery.
- The planner estimates the UTF-8 byte length of the native request plus 64 tokens and reserves output space. Required input must fit as a whole. Estimation can reject requests a model-specific tokenizer could fit.
- Limits are cumulative per workspace in the current database. Every attempted dispatch consumes a call. Under the workspace lock the ledger holds the full model window in tokens, plus the configured worst-case input and requested output cost. A per-request `max_cost_nanos` must also cover that full hold, even when the routing estimate is lower. Dry runs exclude unpriced routes under either cap and skip candidates whose holds exceed the configured workspace limits (`workspace_budget_exceeded`). A dry run does not reserve or check the current SQL balance. If prior usage or concurrent requests have exhausted that balance, dispatch fails closed. The two unit prices are integer billionths of a US dollar per token. Version them explicitly. A monetary cap requires priced attempts, including earlier ledger rows. Missing pricing yields an unknown cost when no cap is configured.
- Provider usage settles the hold. Missing usage and uncertain dispatch retain it. Regressing cumulative counts, repeated final usage or an inconsistent Chat Completions token total cause an error and retain the hold. The result contains decimal-string USD at the supplied rates. This is a local estimate and relies on provider-reported counts, declared context size, and accurate operator pricing. Use the response request ID to inspect charged tokens and nanodollars. Closing an interrupted client connection cannot erase a committed reservation.

## Verification

Use `uv run --locked --all-packages pytest -m "providers and not requires_live_provider and not requires_services"` and the disposable PostgreSQL runner. Live smoke is separate. It requires explicit authorization, `AGENTOS_LIVE_SMOKE=enabled`, and `AGENTOS_LIVE_CONFIG` containing a one-call, cost-capped public route named `smoke` and credential references. Run only the `providers and requires_live_provider` marker for that lane.
