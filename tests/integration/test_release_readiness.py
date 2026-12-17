"""Phase 12 release readiness: full reference journey, restart inspection, replay, package data."""

from __future__ import annotations

import json
from importlib.metadata import requires
from importlib.resources import files
from pathlib import Path

import pytest
from agentos import AgentOSClient
from agentos.observability import EvalSuiteRequest
from test_local_foundation import cli, server
from test_security_approvals import approval_workflow

pytestmark = pytest.mark.release


def test_package_data_and_client_isolation() -> None:
    server_root = files("agentos_server")
    for asset in (
        "examples/release_review.json",
        "examples/memory_review.json",
        "ui/index.html",
        "ui/styles.css",
        "ui/app.js",
        "migrations/versions/0011_schedule_cron_and_indexes.py",
        "migrations/versions/0012_agent_studio_teams_arena.py",
    ):
        assert server_root.joinpath(asset).is_file(), f"Missing packaged resource: {asset}"

    reqs = [r.lower() for r in (requires("agentos-client") or ())]
    assert len(reqs) == 1 and reqs[0].startswith("pydantic")


def test_full_reference_journey_approval_denial_restart_and_offline_replay(tmp_path: Path) -> None:
    profile = tmp_path / "release_journey"
    assert cli("init", "--data-dir", str(profile)).returncode == 0

    wf = approval_workflow(with_publish=True)

    # 1. Publish reference journey workflow and submit two runs (approve vs deny).
    with server(profile, tmp_path / "phase1.log", "--enable-artifacts", "--enable-ui") as port:
        client = AgentOSClient.from_local_profile(profile, port=port)
        rev = client.publish_workflow("release-journey", wf)
        approved_run = client.submit_run("release-journey", rev.revision, idempotency_key="ref-ok")
        denied_run = client.submit_run("release-journey", rev.revision, idempotency_key="ref-no")

        assert client.wait_for_run(approved_run.id).status == "waiting_approval"
        assert client.wait_for_run(denied_run.id).status == "waiting_approval"
        pending = {a.run_id: a for a in client.list_approvals(status="pending")}
        assert set(pending) == {approved_run.id, denied_run.id}

    # 2. Restart server: pending approvals survive; approve one and deny the other.
    with server(profile, tmp_path / "phase2.log", "--enable-artifacts") as port:
        client = AgentOSClient.from_local_profile(profile, port=port)
        client.decide_approval(
            pending[approved_run.id].id, "approve", reason="approved for release"
        )
        client.decide_approval(pending[denied_run.id].id, "deny", reason="blocked by reviewer")

        ok_final = client.wait_for_run(approved_run.id, stop_on_approval=False)
        no_final = client.wait_for_run(denied_run.id, stop_on_approval=False)
        assert ok_final.status == "succeeded"
        assert no_final.status == "failed" and no_final.error_code == "approval_denied"

        # Exactly one published artifact for the approved run, zero for the denied run.
        ok_arts = client.list_artifacts(run_id=approved_run.id)
        no_arts = client.list_artifacts(run_id=denied_run.id)
        assert len(ok_arts) == 1 and no_arts == []

    # 3. Second restart: inspect history, traces, artifacts, evals, metrics, and replay.
    with server(profile, tmp_path / "phase3.log", "--enable-artifacts") as port:
        client = AgentOSClient.from_local_profile(profile, port=port)
        persisted = client.get_run(approved_run.id)
        assert persisted.status == "succeeded"
        events = client.get_run_events(approved_run.id)
        event_types = [e.type for e in events]
        assert "approval.requested" in event_types and "approval.approved" in event_types
        assert event_types[-1] == "run.succeeded"

        spans = client.list_traces(run_id=approved_run.id)
        assert len(spans) >= 5
        assert "resourceSpans" in client.export_otlp(approved_run.id)

        art_detail = client.get_artifact(ok_arts[0].id)
        assert art_detail.content is not None
        report = json.loads(art_detail.content)
        assert report["run_id"] == approved_run.id and len(report["findings"]) == 4

        # Offline deterministic replay suppresses side effects and reproduces findings cleanly.
        replay = client.replay_run(approved_run.id)
        assert replay.deterministic is True
        assert replay.side_effects_suppressed >= 1
        assert len(client.list_artifacts(run_id=approved_run.id)) == 1

        # Offline eval suite on the same published workflow revision.
        eval_res = client.run_eval_suite(
            EvalSuiteRequest.model_validate_json(
                json.dumps(
                    {
                        "suite_name": "release-gate",
                        "workflow_id": "release-journey",
                        "revision": rev.revision,
                        "cases": [
                            {
                                "id": "full-notes",
                                "notes": "migration rollback compatibility known issues",
                                "expected_terms": {"migration": True},
                            }
                        ],
                    }
                )
            )
        )
        assert eval_res.score == 1.0

        metrics = client.get_metrics()
        assert metrics.runs_total == 2
        assert metrics.artifacts_total == 1
        assert metrics.eval_runs_total == 1
        assert metrics.approvals_by_status["approved"] == 1
        assert metrics.approvals_by_status["denied"] == 1
