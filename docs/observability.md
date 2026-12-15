# Evaluations, structured tracing, and workspace analytics

AgentOS records sanitized execution telemetry and supports deterministic offline workflow evaluation suites.

## Offline evaluation harness

Run an evaluation suite against any published workflow revision via `POST /api/v1/evals/runs`. Each case injects bounded input notes and expected checklist findings without network egress or external side effects.

- `POST /api/v1/evals/runs` executes and persists a suite run with per-case scores and latency.
- `GET /api/v1/evals/runs` and `GET /api/v1/evals/runs/{eval_id}` inspect persisted evaluation runs.
- `GET /api/v1/evals/compare?baseline={id}&candidate={id}` computes score deltas and identifies regressed or improved cases.

### Find a dropped requirement

Start a [local API](quickstart.md) on the default port. Run the following in a second terminal with the same profile. Add `--data-dir <profile>` if you selected a custom location.

```console
uv run --locked --all-packages python examples/offline-regression/compare.py
```

The [example](../examples/offline-regression/compare.py) publishes two immutable revisions of `regression-example`. Both see the same synthetic notes. The first checks migration and rollback. The second accidentally drops rollback. With the same expectations, the first scores 1.0 and the second scores 0.5. The script succeeds when the comparison flags `release-notes` as regressed. In a release gate, fail when `regressed_cases` is nonempty instead. Repeating the example keeps both revisions and appends two more evaluations.

Every case needs a distinct ID and at least one expected term. A missing finding earns no credit, even when the expected value is false. Score comparisons require the same IDs and expectation maps. Incompatible suites return HTTP 409 with `incompatible_cases`. Input notes are not retained for comparison. Keep the notes fixed in a reviewed fixture when measuring the effect of a revision change.

## OpenTelemetry-compatible tracing

Step attempts, tool invocations, and evaluation runs automatically record sanitized spans in `trace_spans` (no prompts, completions, credentials, or raw tool bodies).

- `GET /api/v1/traces?run_id={run_id}` lists ordered spans for a run or trace.
- `GET /api/v1/traces/{trace_id}/otlp` exports OTLP JSON (`resourceSpans`) compatible with OpenTelemetry collectors.

## Workspace analytics

`GET /api/v1/metrics` returns live workspace-scoped counts and aggregations across runs, step attempts, average step duration, tool operations, approvals, artifacts, evaluation runs, and model token/nanodollar totals.
