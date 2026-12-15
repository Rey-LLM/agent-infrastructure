# Local release-review measurements

These measurements cover the bundled two-checklist workflow and join on one Windows x64 workstation with CPython 3.12.16 and SQLite 3.55.0. They exclude model providers, PostgreSQL and external tools. Run from the repository root after [setup](../CONTRIBUTING.md).

```console
uv run --locked --all-packages python scripts/benchmark_local.py --runs 30 --concurrency 1
uv run --locked --all-packages python scripts/benchmark_local.py --runs 30 --concurrency 4
uv run --locked --all-packages python scripts/benchmark_local.py --runs 30 --concurrency 4 --trace-memory
```

The script creates a fresh private profile and starts the real API, worker and async SDK in one process on loopback. It publishes once, warms up with one run, and measures 30 more submissions. Each client slot holds one request through terminal observation with a 20 ms poll interval. Queueing for a client slot is excluded from per-run latency. Overall throughput covers wall time for the batch. A SQLAlchemy listener counts statements including background work, transaction setup and polling. The script checks every result and the final cumulative attempt count. Any failure invalidates the batch.

## Before and after local wake-up

The baseline is `3316b8a` with this benchmark script. Workers previously waited for the next idle database poll, up to 100 ms, even for a submission in the same process. The change signals the worker after commit. The [lease design](adr/0004-node-leases.md) still relies on SQL for recovery.

Each row shows the median of three independent batches for each metric. Per-batch p95 uses nearest rank. No memory tracing was active for these rows.

| Clients | Worker | Median ms | p95 ms | Runs/s | SQL statements per batch | Process CPU seconds |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | Poll only | 156.39 | 249.36 | 5.81 | 3295 | 1.906 |
| 1 | Wake and poll | 75.16 | 163.21 | 10.75 | 3107 | 1.547 |
| 4 | Poll only | 351.04 | 453.23 | 11.09 | 3451 | 2.016 |
| 4 | Wake and poll | 354.97 | 473.43 | 10.77 | 3430 | 2.016 |

Single-client batch medians ranged from 153.29–157.20 ms before and 64.90–77.22 ms after. With four clients the throughput ranges overlapped (10.88–11.60 and 10.17–11.38 runs/s). The new four-client p95 was higher. A busy worker spends little time waiting for a wake-up. This experiment establishes no improvement in saturated throughput. Hardware load and Windows timer resolution can affect the results.

A separate four-client batch with Python allocation tracing peaked at 4,673,294 bytes before and 4,857,197 after. Traced allocations remaining after collection were 179,188 and 157,188 bytes respectively. This covers new Python allocations after warm-up in a short combined client/server process. It excludes native SQLite buffers and cannot establish long-term memory stability. Tracing roughly halved throughput, so do not mix traced and untraced results.
