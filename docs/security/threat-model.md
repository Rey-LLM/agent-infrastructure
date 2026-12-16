# Threat model

## Trust boundaries

The local profile trusts the host operator and a private data directory. A browser tab, caller-supplied identifiers, and request metadata are untrusted. The CLI presents a generated per-install credential to a loopback API. The API derives workspace scope from the authenticated principal and queries a local SQLite file. Local administrator and same-user process compromise are outside this profile's protection.

Hosted operation introduces separate identities, a reverse proxy, workers, shared storage, and operator-held secrets. Provider, tool, event, plugin, and executor integrations each introduce a distinct trust boundary.

| Boundary or asset | Abuse case | Control and evidence owner |
| --- | --- | --- |
| Local listener and credentials | Cross-origin browser requests, alternate Host or proxy headers, accidental credential disclosure | API rejects unapproved Host, Origin, and forwarded headers and requires bearer authentication for protected routes. Bootstrap provisions private files. Phase 1 tests the real HTTP boundary and sanitized diagnostics. |
| Workspace data | Identifier substitution, SQL injection, or loss during restart | Persistence scopes queries by authenticated workspace and uses bound parameters. Foundation tests exercise auth, schema state, and restart. Workflow publication tests verify immutable scoped revisions and transactional audit on SQLite and PostgreSQL. |
| Workflow publication | Ambiguous instruction fields, spoofed workspace, or duplicate publish | The HTTP boundary authenticates and bounds JSON input. The compiler validates a finite fixture graph before storage. Workspace scope and actor come from the authenticated principal. SQL uniqueness deduplicates concurrent publication and its audit. |
| Durable jobs and tool effects | Stale worker, duplicate job, ambiguous effect, or runaway usage | Fixture transitions check current ownership and time before accepting results. Durable call reservations constrain retries and parallel branches. Interruption and stale-writer tests exercise both SQL dialects. External effects require broker and ledger controls. |
| Model and integration data | Injected instructions, provider leakage, or misuse of an endpoint | Adapters treat returned content as data. Authorized policy and bounded egress own dispatch. Relevant gateway and integration phases verify denied paths with inert fixtures. |
| Untrusted execution | Host data access or resource exhaustion | Dedicated Linux executor requires verified isolation and limits before enablement. Phase 6 owns this gate. |
| Dependencies, capture, and backups | Unreviewed package changes or data exposed outside the live database | Tooling owns dependency locks and provenance. Logging allowlists metadata. Operators protect and verify backups. |

Prompt injection within otherwise authorized actions, already dispatched effects, supply-chain compromise, and privileged host access remain material residual risks as integrations become available. Record new controls and their verification before exposing each integration.

## Model gateway

The operator owns route aliases, approved destinations, model IDs, price revisions, limits and environment variable references in an owner-only gateway file. Enable it explicitly for the local server. Clients choose an alias and submit bounded structured input. Each fallback must satisfy the same locality and data policy. The network adapter connects only to filtered DNS answers with TLS verification and redirects disabled. An explicitly named unauthenticated loopback service is the sole HTTP exception. Proxy environment and cookies are disabled.

Routing modes (`configured`, `free_only`, `local_only`, `budget_controlled`, `quality_first`) further narrow eligible candidates and never expand access beyond the operator's approved route and classification boundary. Unknown pricing (`price: null`) is never treated as free: `free_only` admits only candidates with explicit zero pricing (`input_nanos == 0` and `output_nanos == 0`) that are either loopback local or explicitly declared `tier: "free"`. Both `budget_controlled` mode and per-request `max_cost_nanos` reject unpriced candidates. `local_only` rejects any non-loopback candidate regardless of route classification. Loopback capability discovery (`POST /api/v1/models/discover`) probes only configured literal `127.0.0.1` endpoints (`ollama`, `llama_cpp`, or loopback `compatible`) with redirects, cookies, and proxy environment disabled and strict response-size and timeout bounds; remote providers are never probed during discovery.

Workflow nodes (`fixture_agent`) remain deterministic and offline by default. Opting a node into `model_route` requires `--enable-gateway`, blocks sending private actor `memory_query` context to any `public` route (`model_egress_denied`), frames notes and local memory as untrusted data, enforces the workspace SQL budget and selected routing mode, validates structured JSON output against the node's declared checklist schema, and causes offline replay to report `uncaptured_model_output` rather than contacting any provider.

Treat model output and tool proposals as untrusted data. Validate proposal names, arguments and completion before returning them. No proposal invokes a tool. Audit attempts, usage and reservation state without storing prompts, completions or credentials. Unknown consumption retains its full reservation. A privileged operator can change configuration or recorded usage. Upstream prices, tokenizer behavior and provider retention remain external dependencies.

## Local memory and state

Session patches use a fixed data schema with optimistic revision guards. The API derives ownership from authentication. Memory is private to one actor and workspace and always treated as untrusted data. Exclude expired or deleted items at read time. Only items with explicit indexing consent may be projected to an operator-configured, dedicated loopback Qdrant service. The index receives deterministic vectors and identifiers. Vectors can leak information about source content, so the operator must protect the index. Verify every search hit against live SQL ownership, expiry, consent and revision before exposing content. No retrieval may authorize a tool or supply trusted instructions.

## Fixture tool broker

The worker may invoke one declared native fixture tool per agent attempt. The server fixes the available names, manifest revisions, empty input schema and read or local marker behavior. The operator can disable dispatch. Treat tool output as untrusted bounded data. A model proposal, prompt, memory record or caller-supplied name cannot install a handler or confer authority.

Persist intent alongside the reservation. Check run, actor, immutable workflow, node, budget, current authorization, schema digest, lease and attempt again at dispatch. Store the fenced receipt before releasing the step. A marker is an internal SQL row keyed by the logical operation and committed with its receipt. An interrupted dispatch has unknown outcome. Only pure reads and transactionally deduplicated local markers are eligible for retries. Network tools, external writes and untrusted programs remain disabled.

## Trusted local tool plugins

Installing Python code into the service environment is a privileged operation. The operator must review the entire package, dependencies and installation environment before installation. A trusted plugin runs with the server's full privileges. The digest check detects accidental source changes and does not isolate Python code, attest dependencies, control bytecode caches or protect against a compromised host.

Require explicit server opt-in and an owner-only allowlist. Resolve an installed, uniquely named distribution at the approved version. Verify the declared entry point, host API version, top-level source location and SHA-256 before loading any approved handler. No automatic install, plugin name supplied by a model, URL or workflow may trigger an import. Only approved read-only handlers with empty arguments and a bounded notes result are supported. A workflow must pin its tool manifest digest. Missing, disabled or changed registrations deny dispatch. Do not activate a plugin in an environment containing untrusted code.

## Scoped MCP client and server transports

Connecting to an MCP server introduces a process or loopback HTTP trust boundary. The local MCP client requires explicit opt-in (`--enable-mcp`) and an owner-only `mcp.json` allowlist. Stdio servers execute operator-configured local commands with an explicit environment allowlist; Streamable HTTP clients permit only literal `127.0.0.1` endpoints with redirects disabled and optional `AGENTOS_KEY_`-prefixed bearer credentials. Every MCP tool must be approved by local name, remote tool name, and canonical SHA-256 of its discovered name, description, and input schema. The client performs an official MCP protocol handshake and re-verifies the remote tool schema at startup and before every tool invocation, denying dispatch on any schema drift or missing tool. Returned text is treated as untrusted bounded data.

The opt-in loopback MCP server (`--enable-mcp-server`) mounts Streamable HTTP at `/mcp` behind the same Host, Origin, no-proxy, and bearer token authentication controls as the v1 API. Exposed tools are workspace-scoped and read-only. Remote unauthenticated MCP endpoints and approval-free write tools remain disabled.

## Durable approvals, workspace artifacts, and sandbox boundary

Durable `Approval` nodes (`mode: "durable"`) pause execution in SQL (`waiting_approval`) until an authenticated workspace principal records an explicit `approve` or `deny` decision via `/api/v1/approvals/{approval_id}/decision`, or until the approval TTL expires. Every decision acquires the run lock, validates workspace ownership and pending state, and records an immutable audit entry. Default `Approval` nodes (`mode: "closed"`) remain fail-closed (`approval_unavailable`).

Side-effecting tools with effect class `workspace_artifact` (such as `publish_report`) require a durable approval ancestor in the workflow DAG and a verified `approved` record in SQL at both dispatch and receipt commit. Artifacts are scoped to the workspace, content-hashed (SHA-256), and deduplicated by logical `operation_id` across retries.

Untrusted code execution uses a fail-closed sandbox policy interface (`SandboxPolicy`, `PolicyEnforcedSandbox`). Execution requires an explicitly provisioned Linux isolation backend with bounded CPU, memory, timeout, and disabled network egress. On unsupported or unprovisioned hosts (including Windows), sandbox execution always denies with `sandbox_unavailable` without spawning host processes.

The Linux CI probe runs only a fixed, repository-owned test under bubblewrap as a non-root user. It checks namespace separation, capabilities, environment scrubbing, a read-only system tree, private scratch space and per-process limits. No HTTP request, plugin or workflow supplies code to the probe. It grants no runtime authorization. A future executor still needs aggregate resource limits, syscall policy, bounded output and reliable descendant cleanup on timeout or cancellation. Never relax a host namespace or AppArmor policy to make the probe pass.

## Opt-in local web dashboard

The local web dashboard and visual DAG editor require explicit opt-in (`--enable-ui`). Assets are bundled inside `agentos-server` with zero external CDN requests and served under strict `Content-Security-Policy` (`default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'`), `X-Frame-Options: DENY`, and `Referrer-Policy: no-referrer`. The server never embeds credentials in UI responses; operators enter the local bearer token in-memory in the browser and all API calls remain protected by same-origin `Host`/`Origin` checks and bearer authentication.

## Hosted identity, RBAC, and backups

Hosted deployments verify signed JWT credentials (`HS256` or `RS256`) with strict issuer, audience, expiration, workspace claim, and role (`viewer`, `operator`, `admin`) checks. Every request derives workspace scope solely from verified claims and enforces role permissions (`viewer` read-only, `operator` read/write/approve, `admin` full workspace administration). `agentos serve --profile hosted --hosted-config <path>` requires PostgreSQL (`AGENTOS_DATABASE_URL`) and verified JWT configuration. `agentos db backup` produces consistent online SQLite backups with SHA-256 manifests, and `agentos db restore` requires an exact SHA-256 match and post-restore integrity verification before replacing a profile database.

## Secret protection and prompt injection defenses

High-confidence credential patterns (PEM private keys, AWS/OpenAI/Anthropic/GitHub/Google API keys, JWTs, bearer tokens) are actively rejected on memory writes (`422 secret_detected`) and redacted from persisted trace span attributes and approval decision reasons (`guards.py`). Untrusted memory records forwarded to local Model Gateway routes are wrapped with random per-request boundary nonces (`untrusted_memory_boundary`) and an explicit data-only policy notice, and heuristic prompt-injection indicators are recorded as sanitized security spans without elevating untrusted content to authority. Sandbox dry-run checks (`/api/v1/sandbox/check`) reject null bytes, path traversal, network egress, excessive timeouts, and unapproved binaries before backend dispatch.

Redact recognized complete and truncated private key blocks before persistence and recheck trace attributes on export. Reject recognizable secrets from persisted workflow, session, schedule, memory and evaluation inputs and generated reports. Frame every retrieved memory with a data-only notice. Heuristics supply telemetry only. They cannot guarantee detection. Inspect prior exports and rotate exposed keys. Restore accepts a trusted digest and an isolated matching-head snapshot. It verifies staged content before replacement. Keep backup files in private directories.

## Hosted bootstrap boundary

Only an operator with database credentials runs `db migrate --profile hosted` during a maintenance window. Provision named workspaces explicitly. Treat the database and the identity issuer as trusted authorities. A valid token cannot create its own workspace. Separate the migration role from runtime permissions for shared deployments. Do not give HTTP principals schema privileges.

The Compose example binds the published port to host loopback. Its internal bridge, environment variables, host administrators and Docker daemon form one trust domain. The demonstration shares a database role and uses a symmetric key. Isolate that host, generate fresh credentials outside Git and use a dedicated deployment project. Disable external ingress. Do not deploy this sample on an untrusted network. Keep local UI, profile tokens, plugins and MCP out of hosted mode. Keep private files and credentials out of the image build context. Health checks report schema and key readiness without revealing tenants.

## CLI destination and credential selection

An alternate API URL is a different trust decision. CLI profile discovery must only read `local.token` for the plain HTTP root on literal IPv4 loopback 127.0.0.1. The operator selects a local port. Use an explicit short-lived token from standard input for a hosted server. The SDK refuses to send credentials to non-loopback HTTP origins. TLS trust uses the Python default trust store. The HTTP client does not follow redirects. Never include credentials in example URIs, diagnostic output or issue reports.
