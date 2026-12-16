# Engineering audit

Inspected main at `216dc3a` on Windows x64. Scope included the local and hosted composition roots, SQL and migration history, workers, gateway, recovery, broker, memory, MCP, SDK, dashboard and deployment files. This is a risk-based engineering review. Passing tests establish behavior in the tested scenarios only.

## Data protection

| Finding | Change and evidence |
| --- | --- |
| The PEM pattern consumed only the opening line. A stored trace could retain the payload. | Match complete blocks and truncate an unterminated block at end of input. Recheck legacy header-only masking at export. `test_persistence_guards.py` checks inert blocks, persisted SQL and OTLP export. |
| Secret checks covered memory content but missed other durable inputs. Memory framing depended on a heuristic hit. | Inspect decoded structured inputs including state, workflow terms, memory metadata, evaluation data and schedules. Check artifact content before commit. Frame every retrieved memory context. The model can still be influenced by input. |
| Non-string roles could cause a type error. | Validate the role type before permission lookup. The API still relies on a trusted issuer to assign correct workspace and role claims. |
| Restore checked the source and replaced the live DB before checking application compatibility. Sidecar removal preceded staging. Backup could overwrite a profile file. | Verify the staged copy's digest, SQLite integrity, packaged head, table columns, local workspace and references. Checkpoint the current WAL and fail on outstanding sidecars before atomic replacement. Refuse existing backup paths. Test unrelated SQLite and stale schema with unchanged original bytes. |

Redaction uses a bounded list of known patterns. It cannot detect every credential or protect backups created before the fix. Inspect historical traces, reasons and exports, rotate exposed credentials and protect the underlying storage. A hash validates bytes against a trusted digest. It cannot establish the identity of a backup's author.

## Remaining boundaries

- The scheduler serializes run mutations. Provider and broker calls are separate from SQL commits. A lost external response cannot prove that a remote side effect did not occur. Keep unknown usage reserved.
- The sandbox backend shipped here always reports unavailable. Its argument builder is not an executor. CPU, memory, process, filesystem, network and deadline enforcement have no live Linux evidence. Do not enable untrusted execution.
- Plugins execute as the service account. MCP and prompt checks reduce specific risks. They cannot establish that arbitrary programs are safe.
- Hosted RBAC tests exercise disposable PostgreSQL and signed identities. The local UI connects to a local owner profile. The container and hosted deployment need separate verification.
- The workflow engine runs checklist fixtures. The gateway exposes real wire adapters separately. Live-provider behavior, billing and remote service limits remain unverified.

## Checkpoint recovery and comparison

A finished snapshot used to produce a queued child with no runnable steps. Conditional children could also become ready without applying predicates, and fork admission did not distinguish two different checkpoint IDs. The scheduler now resolves restored state in the admission transaction using the normal transition routine. A fork records its source in the existing workspace audit table. Only closed, successful dependencies carry forward. Recovered decisions require fresh consent.

Offline replay previously substituted release notes for external tools and ignored missing memory context. It now marks affected paths incomplete. A recorded decision can explain an old result without transferring permission to a new run. Regression cases in `test_recovery_replay.py` ran on both databases. Historical forks without origin metadata cannot be reliably matched to an incoming checkpoint retry.

## Dashboard request scope

On Windows x64 with Chrome 158 and a loopback SQLite profile, Playwright counted request events from a new page through a successful connection with automatic refresh off. The original dashboard at `1f6cd15` made 22 requests including 18 API reads and two disabled-gateway responses. It requested memory before the operator opened that panel. Loading only the active view reduced this to 8 requests including four API reads (workspace, metrics, catalog and recent runs). The original profile held one demo run. The regression test starts empty and checks the exact API paths, excluding one deliberate failed sign-in. These counts measure request fan-out only. No latency or capacity claim follows.

At 390 CSS pixels the original overview body measured 428 pixels. The browser test now checks the body width of every panel against the viewport. The horizontal navigation and long tables can scroll within their own containers. Desktop and narrow-window captures are in the [dashboard walkthrough](docs/dashboard.md).

## Hosted startup

The original Compose service supplied PostgreSQL and JWT environment variables but launched a loopback SQLite process with no initialized profile. Its separate vector container was never selected. The hosted launcher had no CLI path for provisioning workspaces, accepted ignored local options, and used a readiness check that specifically required a workspace named `local`.

The [hosted runbook](docs/deployment.md) now separates an explicit transactional migration job from the serving process. The disposable PostgreSQL test creates another empty database, provisions the same named workspace twice, launches the packaged CLI on a real loopback port and checks readiness, authenticated access and unknown tenant denial. JWT checks include short HS256 rejection and RSA public key verification. The Compose recipe removes the unused vector service, mounts a non-secret identity example and limits port publishing to loopback. Docker is unavailable here. YAML checks do not validate image construction, networking, volume permissions or runtime health.

## Schedule concurrency and latency

A full workspace queue raised `RunRejected("queue_full")` out of the scheduler task. The SQLite regression reproduced the exception before the fix. Due work now backs off without consuming a slot. Manual triggers and status updates now lock before reading the schedule. They share the recurring dispatch counter and an internal key namespace that HTTP callers cannot occupy. The race test runs two manual actors against one automatic tick for the last slot.

The worker used an unconditional idle delay between scans. [Local measurements](docs/performance.md) show shorter submission-to-observation times with one client after signaling on commit. Four clients showed similar throughput and a higher measured p95. The current implementation retains one fixture worker and the original periodic scan.

## API destination selection

Previously, the CLI loaded a default local bearer token even for an operator-supplied remote URL. If an operator used that option without a separate credential, review the destination and rotate any exposed local credential. There is no evidence here of actual exposure. Regression tests intercept token-file access for alternate destinations, check the SDK transport policy without making external requests, and pipe an ephemeral credential through the CLI to a real loopback server. The compatibility `--token` option can still disclose values through process inspection.

## Evaluation validity

An empty expectation map previously earned a perfect score. Duplicate IDs collapsed when comparing, and different case sets could produce a delta from unrelated totals. New submissions reject empty expectations and repeated IDs. Comparison rejects incompatible IDs and expectations, including ambiguous historical cases. The notes themselves remain outside the comparison contract. The offline example uses identical synthetic text for both revisions.

## Free & Budget Gateway, workflow egress, and flight recorder hardening

- **Unknown pricing is never treated as free**: `Provider.is_free` requires explicit zero pricing (`price is not None and input_nanos == 0 and output_nanos == 0`) combined with local loopback status or `tier == "free"`. Unpriced candidates (`price: null`) are rejected in `free_only` (`unpriced_not_free`), `budget_controlled` (`unpriced_route`), and per-request `max_cost_nanos` checks.
- **Private workflow memory cannot egress to public model routes**: During review of workflow-to-gateway execution (`GatewayBackedModel`), combining `memory_query` with a `public`-classified `model_route` would have forwarded private actor memory to an external provider. `GatewayBackedModel` now fails closed with `model_egress_denied` unless the target route is `local` (`127.0.0.1`), matching `ModelRequest` validation.
- **Loopback-only discovery**: `POST /api/v1/models/discover` probes only configured literal `127.0.0.1` endpoints with redirects, cookies, and proxy env disabled and a 256 KiB cap; remote providers return `skipped_remote` without outbound network traffic.
- **SDK redirect denial**: `AgentOSClient` explicitly rejects HTTP 3xx responses with `redirect_denied` instead of attempting to parse redirect bodies.
- **Sanitized flight recorder and portable workflow imports**: `POST /api/v1/workflows/import` checks `PortableWorkflowBundle` inputs for recognizable secrets and verifies the compiled SHA-256 digest (`bundle_digest_mismatch` on tampering). `GET /api/v1/runs/{run_id}/flight-recorder` excludes private memory contents and re-redacts stored approval reasons and trace span attributes before hashing and export.
