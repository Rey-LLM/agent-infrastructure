# Checkpoints, deterministic offline replay, and workflow schedules

AgentOS persists step-level checkpoints for every settled node and supports deterministic offline replay and recurring workflow schedules.

## Durable checkpoints and fork/resume

Every non-retry step completion records an immutable snapshot of all step states and outputs in `run_checkpoints`.

- `GET /api/v1/runs/{run_id}/checkpoints` lists ordered checkpoints for a run.
- `POST /api/v1/checkpoints/{checkpoint_id}/fork` (with an `Idempotency-Key` header) creates a live run. It copies successful outputs whose entire dependency chain is retained. It evaluates predicates again and requests fresh approval for every durable gate and its downstream work. A complete pure fork may immediately return `succeeded` with zero new calls. Forks never inherit the earlier run's permission to publish. Reuse a key only for the same checkpoint and actor. A different checkpoint or a normal submission using that key returns 409. Forks made before the origin audit was added have no verifiable origin. Use a fresh key for those.

## Deterministic offline replay

`POST /api/v1/runs/{run_id}/replay` re-evaluates a run's pinned workflow revision offline without invoking any external tool handlers, MCP servers, plugins, or artifact writes. It reports `deterministic`, `steps_replayed`, `side_effects_suppressed`, and per-node finding diffs. The `comparison` value is `match`, `different` or `incomplete`. Check the per-node reason before treating a difference as a regression. Memory snapshots and third-party tool outputs are deliberately omitted from checkpoints. Those nodes and dependents are unavailable for independent replay, even when the original findings look plausible. An active run returns 409. Replay of a recorded approval reads the decision without authorizing new actions.

## Recurring workflow schedules

- `POST /api/v1/schedules` registers a named interval schedule pinned to a published workflow revision with optional `max_runs`.
- `GET /api/v1/schedules` and `GET /api/v1/schedules/{schedule_id}` inspect schedule state and `last_run_id`.
- `POST /api/v1/schedules/{schedule_id}/pause`, `/resume`, and `/cancel` manage lifecycle transitions.
- A background scheduler loop dispatches due active schedules idempotently under row locks.
