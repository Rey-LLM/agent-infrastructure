# 0001. Adopt a local-first modular monolith

**Status** Accepted 2026-12-15

## Decision

Use a uv workspace with independent `agentos-client` and `agentos-server` distributions. Share typed wire contracts through the client package. Use FastAPI, Pydantic v2, async SQLAlchemy 2, and packaged Alembic migrations. Use standard-library SQLite through aiosqlite locally and asyncpg for PostgreSQL. Resolve and verify runtime dependencies in Phase 1 before declaring compatibility. The project retains its Apache-2.0 license. The public package names are working names pending publication checks. [uv workspaces](https://docs.astral.sh/uv/concepts/workspaces/) · [SQLAlchemy SQLite dialect](https://docs.sqlalchemy.org/en/20/dialects/sqlite.html) · [Alembic recipes](https://alembic.sqlalchemy.org/en/latest/cookbook.html)

Local bootstrap provisions one workspace and a per-install bearer credential in a private directory. Bind to IPv4 loopback, enforce Host and Origin for the bound port, and accept credentials through an authorization header. Serve only when the schema matches the packaged head. PostgreSQL migration and connection tests can run against a disposable instance before hosted auth is built. Hosted HTTP stays disabled until its identity and deployment gates pass.

Require a SQLite build with the WAL reset fix, which upstream ships in 3.51.3 onward with specific backports. Both uv-managed CPython builds inspected here carry SQLite 3.55.0. Use foreign keys, bounded busy waits, serialized local write transactions, and WAL on a local filesystem. Keep migrations and transactions portable. Later, PostgreSQL workers will claim jobs in short transactions with fencing. Persist state, events, and enqueue decisions together and commit before I/O. [SQLite WAL](https://sqlite.org/wal.html#walresetbug) · [PostgreSQL locking clauses](https://www.postgresql.org/docs/current/sql-select.html#SQL-FOR-UPDATE-SHARE)

## Alternatives and integration decisions

| Component | Assessment and decision |
| --- | --- |
| Temporal | Its MIT-licensed service offers durable workflows, timers, and retries. Its small production topology includes a Temporal server and PostgreSQL. Its SQLite dev server is documented for development and tests. Start with a bounded SQL DAG and revisit Temporal if hosted orchestration outgrows it. [Service repository](https://github.com/temporalio/temporal) · [Deployment guide](https://docs.temporal.io/self-hosted-guide/small-deployment) |
| LangGraph | Its MIT-licensed graph library has pluggable checkpointers and resumable graph state. AgentOS needs to own tenant policy, approvals, and event history. Keep the internal representation simple and evaluate an interoperability adapter against a real graph later. [Project](https://github.com/langchain-ai/langgraph) · [Persistence](https://docs.langchain.com/oss/python/langgraph/persistence) |
| LiteLLM | Routing and fallback overlap with the product. Keep a small provider port until a gateway can demonstrate the required egress enforcement, stream fidelity, and accounting for an implemented provider. [Routing docs](https://docs.litellm.ai/docs/autorouter_sdk/routing) |
| MCP | Prefer the maintained official Python SDK. Verify and pin the SDK and protocol revision together when exercising stdio and Streamable HTTP. [SDK](https://github.com/modelcontextprotocol/python-sdk) · [Transport specification](https://modelcontextprotocol.io/specification/latest/basic/transports) |
| Redis and Qdrant | Use SQL for durable jobs and events. Revisit Redis when measured load justifies a secondary service. Start memory retrieval in SQL and add Qdrant as an opt-in rebuildable projection with SQL authorization. [Redis persistence](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/) · [Qdrant multitenancy](https://qdrant.tech/documentation/manage-data/multitenancy/) |
| Dashboard | Serve a static Vite build under the API origin. Vite supports static hosting and a configured base path. Pick and test a Node release when the web package lands. [Vite static deploy](https://vite.dev/guide/static-deploy) |
| Sandbox | Evaluate gVisor in a dedicated Linux lane with actual kernel/runtime isolation and resource checks. Require a separate placement decision before considering KVM-based microVMs. Keep executor capability unavailable before that gate. [gVisor Docker guide](https://gvisor.dev/docs/user_guide/quick_start/docker/) · [Firecracker](https://github.com/firecracker-microvm/firecracker) |

## First executable slice

Build local initialization and migration, a doctor command, health and OpenAPI endpoints, and an authenticated workspace read. Exercise a fresh profile, restart against its existing schema, verify denial across workspace boundaries, and exercise the same migration through an isolated local PostgreSQL service lane. Put packages in `packages/`, tests in `tests/`, and migration resources inside the server wheel so the launcher works outside the checkout.
