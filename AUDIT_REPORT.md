# Engineering audit

## RC2 follow-up on 16 December 2026

| Issue | Change and evidence |
| --- | --- |
| A step could invoke a tool before rejecting a missing gateway, unknown route or forbidden public memory use. | Validate the route before invoking the broker. The HTTP regression checks that a denied step retains a stopped audit record with no dispatch timestamp. This cannot preclude later provider or balance failures. |
| A local model could hit a 30-second socket timeout or 35-second step timeout before the configured route deadline. | Use the remaining local route deadline for reads and allow the worker at least five seconds of overhead. The real LM Studio run used a 90-second route. It did not measure a 90-second cold start. |
| Normal rate checks copied the whole window and summed it per request. A cooldown could end while insufficient tokens had expired. | Track ordered holds and a rolling total. Update it on settlement, rollback and expiry. Test out-of-order admission, late settlement and expiry of multiple holds. |
| Discovery probed the wrong URL behind a path prefix, truncated identifiers before comparing and ignored models after entry 100. | Match full names across the byte-bounded response, preserve the endpoint prefix, accept Ollama model aliases and flag malformed payloads. The display list stays bounded. |
| The bubblewrap builder allowed direct calls without policy validation. Network isolation depended on a permissive policy flag. | Validate before building, require no network, drop capabilities, limit scratch space and mount a narrower system tree read-only. The fixed Linux test grants no runtime execution access. |

For a local Windows microbenchmark, 1,000 successful `Breaker.check_state` calls with 10,000 active holds took a median **320.46 ms** on `cf25961` and **0.27 ms** on RC2 over three trials. Each hold used ten tokens at time 1. The check at time 20 requested 32 tokens with RPM 20,000 and TPM 200,000. This measures only the admission check. Provider latency, SQL and the blocked path are excluded.

## Release candidate review on 2026-12-16

The Gemini handoff reported **19** issues. Its detailed report against the code present at `8af0cc3` actually contains **24** numbered findings. The table uses the original identifiers so all can be checked without publishing private session logs. These are engineering findings of varying severity. Several describe related symptoms. No separate list identifies which 19 the summary counted.

| ID | Finding verified in the baseline | Resolution and regression coverage |
| --- | --- | --- |
| 1.1 | Dry run could select an unpriced candidate with a workspace cap. | Skip it before dispatch and continue to a priced candidate. Both request and SQL checks require room for the full hold. The release demo also exposed a priced model selected under a zero-dollar cap. Planning now skips impossible holds before ranking, including in `quality_first`. |
| 1.2 | Concurrent calls could pass the same RPM slot. | Record the slot before awaiting SQL, release it on failed admission and use the earliest expiry. |
| 1.3 | Provider failures could clear circuit history. | Count provider outages and clear history on success. |
| 1.4 | The configured TPM bound was unused. | Reserve estimated input plus maximum output locally for a rolling minute and reconcile known counts. |
| 2.1 | A definite refusal without prices made all costs unknown. | Record zero for a rejected dispatch. |
| 2.2 | Excessive usage could inflate the ledger. | Discard invalid counts and retain the bounded reservation as unknown. |
| 2.3 | Repeated cancellation could interrupt settlement. | Drain settlement before propagating cancellation. Process death can still leave a hold. |
| 3.1 | Deprecated IPv6 site-local addresses passed public filtering. | Reject the site-local range. |
| 3.2 | Retry delay parsing failed on dates and unusual digits. | Bound ASCII seconds and HTTP dates, ignore invalid values. |
| 4.1 | Empty Chat Completions stream frames were rejected. | Allow empty choices while still requiring a valid completion. |
| 4.2 | Nullable Ollama fields broke decoding. | Normalize optional tool and terminal fields. |
| 4.3 | Nullable Anthropic cache counters failed accounting. | Treat absent optional counters as zero. |
| 4.4 | Gemini usage-only frames, nullable parts and native identifiers were mishandled. | Preserve native IDs and mark generated ones explicitly. Exercise final usage and nullable fields. |
| 4.5 | Failed Responses requests appeared truncated. | Separate failed and incomplete terminal states. |
| 4.6 | Bundle metadata could misrepresent approval, model and tool requirements. | Recompute the manifest from the validated workflow on import. A matching digest does not authenticate the publisher. |

Backend checks live in `tests/integration/test_providers.py`, `test_free_budget_gateway.py` and `test_flight_recorder_and_templates.py`. Separate hardening probes cover credential suffixes ending in punctuation or padding and deeply nested JSON in token preflight (`test_hardening_security.py`). Secret pattern matching is heuristic.

### Control plane findings

| ID | Finding verified in the baseline | Resolution |
| --- | --- | --- |
| 5.1 | Rounding masked small charges and lost integer precision. | Format decimal strings to nanodollars. Use source digits for large integers when available and show unknown amounts as unpriced. |
| 5.2 | Refreshes duplicated rows, lost selections and hid a locked budget. | Discard superseded responses, preserve valid selections and identify the lock. |
| 5.3 | Late diagnosis results overwrote a different panel and stale diagnoses persisted. | Check the active run and live placeholder. Invalidate cached results on inspection. |
| 5.4 | Session switches reused another revision and path input was unchecked. | Validate the resource ID, clear the revision and fields on change, ignore superseded responses. |
| 5.5 | A required workflow output appeared deselectable. | Use a radio control for the sole output. |
| 5.6 | Focus handlers assumed an active element. | Guard both reads with optional chaining. |
| 5.7 | Clipboard denial and disconnected filters could produce unhandled errors. | Copy displayed artifact JSON, handle denial and use connection-aware refresh. |
| 5.8 | Debugger, palette and filter controls lacked accessible selection state. | Synchronize focus, labels, keyboard navigation, selected options and pressed states. |
| 5.9 | End-of-trace instantaneous spans could disappear. | Leave room for the minimum two-unit bar. |

`tests/browser/dashboard.spec.cjs` exercises the two Chrome journeys, including delayed errors, session changes, clipboard denial, small charges, overlapping refreshes and keyboard controls. Focus nullability and the exact end-of-trace coordinate were also checked in source. Assistive technology and other browser engines remain unverified.

## Earlier engineering review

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

The [hosted runbook](docs/deployment.md) now separates an explicit transactional migration job from the serving process. The disposable PostgreSQL test creates another empty database, provisions the same named workspace twice, launches the packaged CLI on a real loopback port and checks readiness, authenticated access and unknown tenant denial. JWT checks include short HS256 rejection and RSA public key verification. The Compose recipe removes the unused vector service, mounts a non-secret identity example and limits port publishing to loopback. The later RC2 Ubuntu Compose job checks the built images, migration, port binding, readiness, authenticated access and API restart.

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
