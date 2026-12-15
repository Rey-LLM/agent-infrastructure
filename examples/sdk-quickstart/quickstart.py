"""Concise SDK quickstart demonstrating workflows, memory, state, schedules, evals, and sandbox."""

from __future__ import annotations

import argparse
from pathlib import Path

from agentos import AgentOSClient
from agentos.memory import MemoryQuery, MemoryWrite, StatePatch
from agentos.recovery import ScheduleCreate
from agentos.security import SandboxCheckRequest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir", type=Path, help="Local profile directory (default ~/.agentos)"
    )
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    spec = {
        "schema_version": 1,
        "max_model_calls": 2,
        "max_tool_calls": 0,
        "output": "review",
        "nodes": [
            {
                "kind": "fixture_agent",
                "id": "review",
                "memory_query": "rollback",
                "required_terms": ["migration", "rollback"],
            }
        ],
    }

    with AgentOSClient.from_local_profile(args.data_dir, port=args.port) as client:
        mem = client.create_memory(
            MemoryWrite(content="Rollback playbook verified for v0.1.0", source="quickstart")
        )
        hits = client.search_memory(MemoryQuery(query="rollback", limit=3))
        print(f"Memory stored ({mem.id[:8]}), lexical matches: {len(hits.items)}")

        state = client.patch_state(
            "quickstart-session",
            StatePatch(expected_revision=0, changes={"topic": "v0.1.0-rc1", "cursor": "step-1"}),
        )
        print(f"Session state revision {state.revision}: {state.fields}")

        rev = client.publish_workflow("sdk-quickstart", spec)
        run = client.submit_run("sdk-quickstart", rev.revision)
        done = client.wait_for_run(run.id)
        print(f"Run {done.id[:8]} status={done.status}, findings={done.result}")

        sched = client.create_schedule(
            ScheduleCreate(
                name="quickstart-cron",
                workflow_id="sdk-quickstart",
                revision=rev.revision,
                cron="*/15 * * * *",
                max_runs=5,
            )
        )
        print(f"Created cron schedule {sched.name} ({sched.cron})")
        client.cancel_schedule(sched.id)

        sb = client.sandbox_check(SandboxCheckRequest(command="/usr/bin/python3", args=("-V",)))
        print(f"Sandbox check: allowed={sb.allowed} ({sb.reason})")

        metrics = client.get_metrics()
        print(f"Workspace metrics: runs={metrics.runs_total}, steps={metrics.step_attempts_total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
