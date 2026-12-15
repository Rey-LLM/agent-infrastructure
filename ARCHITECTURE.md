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
