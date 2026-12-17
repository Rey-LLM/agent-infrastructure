# AgentOS architecture

AgentOS is a local-first modular monolith. The server owns authorization, transactions, and durable state. The client package owns the CLI and versioned wire contracts. Installing the remote client should pull in no server, database, frontend, or executor dependencies.

```mermaid
flowchart LR
    Client[CLI / SDK] --> API[Versioned HTTP API]
    API --> App[Application services]
    Worker[Worker] --> App
    App --> Domain[Domain rules]
    App --> SQL[(SQLite or PostgreSQL)]
    App --> Broker[Policy and tool broker]
    Broker --> Adapters[Explicitly enabled adapters]
```

The diagram shows the target boundaries. [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) records the paths available in this checkout.

- Adapters implement application ports. The API and worker construct dependencies explicitly. The domain consumes no database or vendor SDK objects.
- A principal's verified membership establishes workspace scope. Apply that scope to every resource lookup, uniqueness rule, and child reference.
- A state transition commits the resulting state, event, and dependent work together. Keep provider and tool I/O outside SQL transactions. See the [foundation ADR](docs/adr/0001-local-first-foundation.md).
- Local mode binds to loopback and persists to SQLite on a private local filesystem. Hosted HTTP requires separately verified identity and PostgreSQL. See the [threat model](docs/security/threat-model.md).
- Published workflow revisions carry a workspace-scoped content digest. Validation bounds the graph and rejects unknown instruction fields before persistence. See [ADR 0002](docs/adr/0002-immutable-workflow-revisions.md).
- Each node has a durable job and an append-only sequence of attempts. Claims, budget reservations, successor scheduling and terminal writes are serialized per run. See [ADR 0004](docs/adr/0004-node-leases.md).

## Reference workflow

Two deterministic agents compare bundled release notes against the same checklist and produce typed findings. A bounded join merges their results in stable order. The first runtime demonstration ends at the merged result. The full reference journey adds a durable approval before the broker can publish a report to the workspace artifact store. It will verify denial, interrupted operation handling, inspection after restart, and offline replay.

## Model Gateway

The [gateway](docs/model-gateway.md) accepts bounded, authenticated generation requests, selects an operator-approved candidate, checks context capacity and reserves a workspace budget before dispatching through the egress transport. The transport uses aiohttp for streaming, request timeouts and custom DNS resolution at connect time. The provider decoders validate final proposals. The SQL ledger retains sanitized attempt metadata. Authenticated clients can inspect declared route capabilities and current workspace budget totals. Admission recomputes these totals under the workspace lock. The fixture scheduler remains isolated from provider egress.

## Memory and state

SQL owns private [memory records and session revisions](docs/memory.md). A projector compares the current and acknowledged item revisions, sends the latest point or deletion to a dedicated Qdrant service outside the transaction and acknowledges only matching revisions. Each search candidate must pass a fresh SQL lookup. Sessions serialize writes under the workspace lock and retain the applied patch alongside its resulting snapshot. The local fixture worker can read lexical context at reservation time. Model routes accept memory context only for local destinations.

## Tool operations

The [tool broker](docs/tool-broker.md) shares the scheduler's per-run lock. Reservation inserts the held operation in the claim's attempt. Dispatch commits before handler invocation, and successful completion requires the corresponding durable receipt. A stable operation identifier deduplicates the optional SQL marker across attempts. The public tool endpoints expose manifests and history. Model proposals remain data.

[Trusted plugins](examples/plugin/README.md) are opt-in, installed Python entry points. The server validates all operator approvals before loading required read-only handlers. A plugin's source digest and provenance contribute to the pinned tool manifest. Plugins execute with server privileges.

Scoped [MCP transports](docs/tool-broker.md) use the official MCP SDK over stdio and authenticated loopback Streamable HTTP (`/mcp`). Clients require `--enable-mcp` and owner-only `mcp.json` with pinned tool schema digests, re-verifying schemas before every dispatch.

## Durable approvals, artifacts, and sandbox boundary

Durable `Approval` nodes (`mode: "durable"`) suspend workflow steps until an authenticated workspace principal approves or denies the request via `/api/v1/approvals/{approval_id}/decision` (or TTL expires). Approval-gated `workspace_artifact` tools (`publish_report` with `--enable-artifacts`) require a durable approval ancestor in the workflow DAG and a verified `approved` record at both dispatch and receipt commit, writing deduplicated SHA-256-hashed reports to `workspace_artifacts`. Untrusted execution uses a fail-closed [sandbox policy boundary](docs/security/approvals.md).

## Agent Studio, Playground, Teams, Templates, and Model Arena

Higher-level agent authoring and evaluation layers build directly on the existing storage, gateway, memory, tool broker, and tracing boundaries (schema head `0012_agent_studio_teams_arena`):

- **Agent Studio (`agent_studio.py`, `agent_revisions`)**: Stores immutable, workspace-scoped versioned `AgentSpec` profiles with routing strategies (`free_only`, `local_only`, `budget_controlled`, `quality_first`, `configured`), pinned tools/MCP digests, persistent memory policy, approval requirements, structured outputs, SHA-256 portable bundle import/export, A2A Agent Card export, and workflow-DAG compilation previews.
- **Agent Playground (`playground_sessions`, `playground_turns`)**: Executes configured agents interactively over SSE streaming (`/turns/stream`) or synchronous requests using `ModelGateway`, `MemoryStore`, `ToolRegistry`, `StateRevision` session memory, and `TraceRepository`, supporting inline human approvals, cancellation, retries, failure diagnosis, and SHA-256 execution reports.
- **Multi-Agent Teams (`teams.py`, `team_revisions`, `team_runs`)**: Orchestrates bounded specialist teams across six patterns (`supervisor_specialist`, `sequential`, `parallel`, `researcher_reviewer`, `developer_tester`, `planner_executor`) with static cycle validation, explicit context isolation (`isolated`, `handoff_only`, `shared_read_only`, `shared_scoped`), team-wide budgets, durable stage checkpoints, and restart-safe approvals/resume.
- **Agent Templates & Model Arena (`agent_templates.py`, `arena.py`, `arena_runs`)**: Ships 8 ready-to-run agent/team templates (clearly separating deterministic `offline_demo` runs from authorized `model_gateway` inference) and a side-by-side Model Arena measuring actual latency, tokens, SQL ledger cost, structured JSON validity, tool-calling compliance, and deterministic eval scores with fail-closed paid authorization.
