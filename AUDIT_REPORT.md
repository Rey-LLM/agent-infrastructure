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
