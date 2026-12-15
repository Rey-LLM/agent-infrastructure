# Evaluations, structured tracing, and workspace analytics

AgentOS records sanitized execution telemetry and supports deterministic offline workflow evaluation suites.

## Offline evaluation harness

Run an evaluation suite against any published workflow revision via `POST /api/v1/evals/runs`. Each case injects bounded input notes and expected checklist findings without network egress or external side effects.

- `POST /api/v1/evals/runs` executes and persists a suite run with per-case scores and latency.
- `GET /api/v1/evals/runs` and `GET /api/v1/evals/runs/{eval_id}` inspect persisted evaluation runs.
- `GET /api/v1/evals/compare?baseline={id}&candidate={id}` computes score deltas and identifies regressed or improved cases.

## OpenTelemetry-compatible tracing

Step attempts, tool invocations, and evaluation runs automatically record sanitized spans in `trace_spans` (no prompts, completions, credentials, or raw tool bodies).

- `GET /api/v1/traces?run_id={run_id}` lists ordered spans for a run or trace.
- `GET /api/v1/traces/{trace_id}/otlp` exports OTLP JSON (`resourceSpans`) compatible with OpenTelemetry collectors.

## Workspace analytics

`GET /api/v1/metrics` returns live workspace-scoped counts and aggregations across runs, step attempts, average step duration, tool operations, approvals, artifacts, evaluation runs, and model token/nanodollar totals.
