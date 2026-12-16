# Checkpoints, deterministic offline replay, and workflow schedules

AgentOS persists step-level checkpoints for every settled node and supports deterministic offline replay and recurring workflow schedules.

## Durable checkpoints and fork/resume

Every non-retry step completion records an immutable snapshot of all step states and outputs in `run_checkpoints`.

- `GET /api/v1/runs/{run_id}/checkpoints` lists ordered checkpoints for a run.
- `POST /api/v1/checkpoints/{checkpoint_id}/fork` (with an `Idempotency-Key` header) creates a live run. It copies successful outputs whose entire dependency chain is retained. It evaluates predicates again and requests fresh approval for every durable gate and its downstream work. A complete pure fork may immediately return `succeeded` with zero new calls. Forks never inherit the earlier run's permission to publish. Reuse a key only for the same checkpoint and actor. A different checkpoint or a normal submission using that key returns 409. Forks made before the origin audit was added have no verifiable origin. Use a fresh key for those.

## Deterministic offline replay

`POST /api/v1/runs/{run_id}/replay` re-evaluates a run's pinned workflow revision offline without invoking any external tool handlers, model gateway providers, MCP servers, plugins, or artifact writes. It reports `deterministic`, `steps_replayed`, `side_effects_suppressed`, and per-node finding diffs. The `comparison` value is `match`, `different` or `incomplete`. Check the per-node reason before treating a difference as a regression. Memory snapshots, model gateway outputs (`uncaptured_model_output`), and third-party tool outputs are deliberately omitted from checkpoints. Those nodes and dependents are unavailable for independent replay, even when the original findings look plausible. An active run returns 409. Replay of a recorded approval reads the decision without authorizing new actions.

## Execution flight recorder & failure diagnosis

- `GET /api/v1/runs/{run_id}/diagnosis` performs a read-only, workspace-scoped root-cause analysis from committed SQL records (`runs`, `node_jobs`, `node_attempts`, `tool_operations`, `approvals`, `run_checkpoints`). It identifies the first failing node, error category, retry count, pending approvals, actionable remediation steps, and the latest safe pre-failure checkpoint ID (`recommended_fork_checkpoint_id`) to fork from.
- `GET /api/v1/runs/{run_id}/flight-recorder` assembles a portable, SHA-256 content-hashed JSON flight recorder bundle containing the run, workflow spec, diagnosis, steps, events, tool receipts, checkpoints, and re-sanitized approval records and trace spans. Recognizable credentials are redacted before export and private memory contents are excluded.

## Reusable templates & portable workflow bundles

- `GET /api/v1/templates` lists curated offline, approval-gated, multi-agent incident triage, and Free & Budget Model Gateway workflow templates.
- `GET /api/v1/workflows/{workflow_id}/revisions/{revision}/export` produces a self-contained, SHA-256 verified `PortableWorkflowBundle` declaring required tools, model routes, and approval gates.
- `POST /api/v1/workflows/import` verifies the bundle digest (`422 bundle_digest_mismatch` on tampering), checks for secrets, compiles the workflow DAG, and publishes the immutable revision idempotently.

## Recurring workflow schedules

- `POST /api/v1/schedules` registers a named interval or five-field UTC cron schedule pinned to a published workflow revision with optional `max_runs`.
- `GET /api/v1/schedules` and `GET /api/v1/schedules/{schedule_id}` inspect schedule state and `last_run_id`.
- `POST /api/v1/schedules/{schedule_id}/pause`, `/resume`, and `/cancel` manage lifecycle transitions.
- A background scheduler loop dispatches due active schedules idempotently under row locks.
- `POST /api/v1/schedules/{schedule_id}/trigger` starts a manual run and consumes one slot even when paused. Tick, status change and manual trigger serialize on the same schedule. Two operators racing a final slot cannot both start a run. A terminal schedule rejects further triggers with 409.
- If a workspace queue is full, a due tick defers that schedule for one second. Its run count is unchanged. Other schedules can proceed. Permanent admission errors pause the affected schedule. Review the pinned revision before resuming.
- The same-process worker receives a wake-up after admission commits. It still scans SQL at idle intervals to find remote work and recover from missed signals. A notification carries no run data or authorization.
