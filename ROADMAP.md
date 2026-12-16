# Roadmap

| Status | Scope |
| --- | --- |
| Implemented | Local profile initialization and diagnosis, portable migrations, loopback HTTP, authenticated workflow publishing and run admission, and an offline two-agent release-review CLI demo with persisted events. The disposable PostgreSQL lane verifies storage behavior. |
| Implemented | Phase 2 per-node fixture execution, conditional branches, join policies, cancellation, bounded retries, fenced claims, and worker recovery on both databases. |
| Implemented | Phase 3 model endpoints with native and compatible protocols, stream normalization, tool proposals and results, ordered fallback, route capability inspection and SQL budget accounting with workspace snapshots. Local wire tests cover all five families. |
| Implemented | Phase 4 private session revisions, persistent memory with TTL and revocation, fixture and gateway context, lexical retrieval and optional Qdrant projection with deterministic word vectors. |
| Implemented | Phase 5 native broker, versioned manifests and optional schema pins, held operations, fenced receipts, local reads and deduplicated fixture markers. |
| Implemented | Phase 5 explicitly activated trusted Python entry points for read-only fixture tools. The installed sample exercises invocation, pinning and deactivation. |
| Implemented | Phase 5 scoped MCP client and server transports (stdio and authenticated loopback Streamable HTTP) using the official MCP SDK with negotiated lifecycle, pinned schema validation, drift denial, revocation and disconnect recovery tests. |
| Implemented | Phase 6 durable workflow approvals, effect-class policy engine, approval-gated workspace artifact store (`publish_report`), and fail-closed sandbox execution boundary. |
| Implemented | Phase 7 offline evaluation harness with regression comparison, OpenTelemetry-compatible structured trace spans (`/api/v1/traces`, OTLP export), and live workspace analytics (`/api/v1/metrics`). |
| Implemented | Phase 8 durable step checkpoints with fork/resume, offline replay with explicit missing-input reasons and side-effect suppression, and recurring schedules with saturation recovery and serialized trigger admission. [Measured worker wake-up](docs/performance.md) improves single-client latency on the tested Windows host. |
| Implemented | Phase 9 zero-server-dependency Python SDK (`AgentOSClient`, `AsyncAgentOSClient`) and expanded remote CLI subcommands in `agentos-client`. |
| Implemented | Phase 10 opt-in local Web Dashboard and interactive SVG visual DAG workflow editor (`--enable-ui`) with strict CSP, a keyboard-accessible canvas, attempt timeline, and local Chrome regression test. |
| Implemented | Phase 11 hosted JWT identity/RBAC verification, atomic `agentos db backup`/`restore` with SHA-256 verification, and container definitions. Hosted migration and HTTP startup verified against fresh PostgreSQL. Ubuntu CI builds the images and verifies Compose startup, authentication and restart. |
| Implemented | Phase 12 full end-to-end reference journey (durable approval, denial, artifact publication, restart inspection, offline replay), isolated `0.1.0rc2` wheel smoke verification, security/cron/MCP/UI/SDK hardening, PostgreSQL 17 + Qdrant verification, runnable examples, and [RELEASE_READINESS.md](RELEASE_READINESS.md). |
| Gated | Live provider checks and billing evidence, remote unauthenticated MCP, untrusted plugins, untrusted Linux sandbox execution, native ARM64 and macOS compatibility require dedicated operating checks. |
| Deferred beyond initial release | Managed SaaS, distributed consensus, a public plugin marketplace, cross-region active-active operation, arbitrary shell tools, and live migration of runs between storage profiles. |
