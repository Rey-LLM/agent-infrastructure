# Checkpoints, deterministic offline replay, and workflow schedules

AgentOS persists step-level checkpoints for every settled node and supports deterministic offline replay and recurring workflow schedules.

## Durable checkpoints and fork/resume

Every non-retry step completion records an immutable snapshot of all step states and outputs in `run_checkpoints`.

- `GET /api/v1/runs/{run_id}/checkpoints` lists ordered checkpoints for a run.
- `POST /api/v1/checkpoints/{checkpoint_id}/fork` (with an `Idempotency-Key` header) creates a new run pre-populated with all succeeded/skipped upstream nodes from that checkpoint so only remaining steps execute.

## Deterministic offline replay

`POST /api/v1/runs/{run_id}/replay` re-evaluates a run's pinned workflow revision offline without invoking any external tool handlers, MCP servers, plugins, or artifact writes. It reports `deterministic`, `steps_replayed`, `side_effects_suppressed`, and per-node finding diffs.

## Recurring workflow schedules

- `POST /api/v1/schedules` registers a named interval schedule pinned to a published workflow revision with optional `max_runs`.
- `GET /api/v1/schedules` and `GET /api/v1/schedules/{schedule_id}` inspect schedule state and `last_run_id`.
- `POST /api/v1/schedules/{schedule_id}/pause`, `/resume`, and `/cancel` manage lifecycle transitions.
- A background scheduler loop dispatches due active schedules idempotently under row locks.
