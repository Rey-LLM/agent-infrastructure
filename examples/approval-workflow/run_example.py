"""End-to-end approval-gated artifact publication example using AgentOSClient."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from agentos import AgentOSClient


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir", type=Path, help="Local profile directory (default ~/.agentos)"
    )
    parser.add_argument("--port", type=int, default=8765, help="Running AgentOS local API port")
    args = parser.parse_args()

    spec = json.loads(Path(__file__).with_name("workflow.json").read_text(encoding="utf-8"))
    with AgentOSClient.from_local_profile(args.data_dir, port=args.port) as client:
        rev = client.publish_workflow("approval-release-example", spec)
        print(f"Published workflow revision: {rev.revision}")

        run = client.submit_run("approval-release-example", rev.revision)
        paused = client.wait_for_run(run.id)
        print(f"Run {paused.id} reached status: {paused.status}")

        pending = [a for a in client.list_approvals(status="pending") if a.run_id == run.id]
        if not pending:
            raise RuntimeError("Expected a pending durable approval request")
        approval = client.decide_approval(
            pending[0].id, "approve", reason="Verified release checklist"
        )
        print(f"Approval {approval.id} settled as: {approval.status}")

        finished = client.wait_for_run(run.id, stop_on_approval=False)
        print(f"Run {finished.id} finished with status: {finished.status}")

        artifacts = client.list_artifacts(run_id=run.id)
        if artifacts:
            detail = client.get_artifact(artifacts[0].id)
            print(f"Published artifact {detail.name} (sha256={detail.sha256[:16]}...)")

        replay = client.replay_run(run.id)
        print(
            f"Offline replay: comparison={replay.comparison}, "
            f"deterministic={replay.deterministic}, "
            f"side_effects_suppressed={replay.side_effects_suppressed}"
        )

        diag = client.diagnose_run(run.id)
        recorder = client.export_flight_recorder(run.id)
        print(f"Diagnosis: {diag.outcome} ({diag.summary})")
        print(
            f"Flight recorder bundle sha256={recorder.sha256[:16]}... ({len(recorder.steps)} steps)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
