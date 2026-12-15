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
- The fixture executor processes one pure DAG in a short SQL transaction after asynchronous run admission. The queued event commits with admission. The result and terminal event commit together. See [ADR 0003](docs/adr/0003-transactional-fixture-execution.md).

## Reference workflow

Two deterministic agents compare bundled release notes against the same checklist and produce typed findings. A bounded join merges their results in stable order. The first runtime demonstration ends at the merged result. The full reference journey adds a durable approval before the broker can publish a report to the workspace artifact store. It will verify denial, interrupted operation handling, inspection after restart, and offline replay.
