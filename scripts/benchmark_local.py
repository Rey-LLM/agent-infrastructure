"""Measure the loopback release review on a fresh, disposable SQLite profile."""

import argparse
import asyncio
import gc
import io
import json
import math
import platform
import sqlite3
import statistics
import tempfile
import time
import tracemalloc
from contextlib import redirect_stdout
from importlib.resources import files
from pathlib import Path

from agentos import AsyncAgentOSClient
from agentos_server.cli import _bind_loopback, _local_server, main
from agentos_server.profile import LocalProfile
from sqlalchemy import Engine, event


async def measure(
    client: AsyncAgentOSClient, count: int, concurrency: int, trace: bool
) -> dict[str, float | int | str]:
    example = files("agentos_server").joinpath("examples/release_review.json").read_bytes()
    revision = await client.publish_workflow("release-review", json.loads(example))
    slots = asyncio.Semaphore(concurrency)
    statements = 0

    def counted(*_: object) -> None:
        nonlocal statements
        statements += 1

    async def submit() -> float:
        async with slots:
            start = time.perf_counter()
            run = await client.submit_run("release-review", revision.revision)
            done = await client.wait_for_run(run.id, poll_interval=0.02)
            if done.status != "succeeded" or not done.result or done.result.model_calls != 2:
                raise RuntimeError("Unexpected release-review outcome")
            return (time.perf_counter() - start) * 1000

    await submit()
    event.listen(Engine, "before_cursor_execute", counted)
    try:
        if trace:
            gc.collect()
            tracemalloc.start()
        start_cpu = time.process_time()
        start = time.perf_counter()
        durations = sorted(await asyncio.gather(*(submit() for _ in range(count))))
        elapsed = time.perf_counter() - start
        cpu = time.process_time() - start_cpu
        result: dict[str, float | int | str] = {
            "system": platform.system(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "runs": count,
            "concurrency": concurrency,
            "median_ms": round(statistics.median(durations), 2),
            "p95_ms": round(durations[math.ceil(count * 0.95) - 1], 2),
            "runs_per_second": round(count / elapsed, 2),
            "sql_statements": statements,
            "cpu_seconds": round(cpu, 3),
        }
        if trace:
            gc.collect()
            retained, peak = tracemalloc.get_traced_memory()
            result.update(retained_bytes=retained, peak_bytes=peak)
    finally:
        event.remove(Engine, "before_cursor_execute", counted)
        if trace:
            tracemalloc.stop()
    metrics = await client.get_metrics()
    if metrics.runs_total != count + 1 or metrics.step_attempts_total != 3 * (count + 1):
        raise RuntimeError("Unexpected run or attempt count")
    return result


async def benchmark(profile: LocalProfile, args: argparse.Namespace) -> None:
    with profile.exclusive(), _bind_loopback(0) as listener:
        port = listener.getsockname()[1]
        server = _local_server(profile, port, profile.read_token())
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Loopback server failed to start")
                    await asyncio.sleep(0.01)
            async with AsyncAgentOSClient.from_local_profile(
                profile.directory, port=port
            ) as client:
                result = await measure(client, args.runs, args.concurrency, args.trace_memory)
                print(json.dumps(result, sort_keys=True))
        finally:
            server.should_exit = True
            await task


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--trace-memory", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.runs <= 1000 or not 1 <= args.concurrency <= min(8, args.runs):
        parser.error("Use 1–1000 runs and 1–8 clients, at most one per run.")
    with tempfile.TemporaryDirectory(prefix="agentos-benchmark-") as temp:
        data = Path(temp) / "profile"
        with redirect_stdout(io.StringIO()):
            if main(["init", "--data-dir", str(data)]) != 0:
                raise SystemExit("Could not initialize the test profile")
        asyncio.run(benchmark(LocalProfile.resolve(data), args))
