"""Flight recorder, failure diagnosis, reusable templates, portability, and token hints."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from agentos.client import AgentOSClient, AgentOSError
from agentos.models import TokenEstimateRequest
from agentos_server.database import workspaces
from agentos_server.flight_recorder import build_flight_recorder, diagnose_run
from agentos_server.recovery import RecoveryError
from agentos_server.templates import builtin_templates
from agentos_server.workflow import compile_workflow
from test_local_foundation import cli, server
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine

pytestmark = pytest.mark.recovery_replay


def test_builtin_templates_all_compile_cleanly():
    templates = builtin_templates()
    ids = {t.id for t in templates}
    assert {
        "release-review",
        "approval-publish",
        "memory-review",
        "conditional-branch",
        "multi-agent-incident-triage",
        "free-gateway-review",
    } <= ids
    for tpl in templates:
        plan = compile_workflow(tpl.spec)
        assert len(plan.revision) == 64


@pytest.mark.asyncio
async def test_diagnosis_and_flight_recorder_workspace_isolation(engine):
    tenant_a = f"ws-{uuid4().hex[:8]}"
    tenant_b = f"ws-{uuid4().hex[:8]}"
    async with engine.begin() as db:
        await db.execute(workspaces.insert().values(id=tenant_a, name="A"))
        await db.execute(workspaces.insert().values(id=tenant_b, name="B"))
    async with engine.connect() as db:
        with pytest.raises(RecoveryError) as exc:
            await diagnose_run(db, tenant_b, "0" * 32)
        assert exc.value.status == 404
        with pytest.raises(RecoveryError) as exc2:
            await build_flight_recorder(db, tenant_b, "0" * 32)
        assert exc2.value.status == 404


def test_flight_recorder_diagnosis_templates_portability_and_token_estimator(tmp_path: Path):
    profile = tmp_path / "local"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    token = (profile / "local.token").read_text(encoding="ascii").strip()

    with server(profile, tmp_path / "srv.log", "--enable-artifacts") as port:
        base = f"http://127.0.0.1:{port}"
        client = AgentOSClient(base, token=token)
        conn = ["--url", base, "--data-dir", str(profile)]

        # 1. Templates catalog via SDK and CLI.
        templates = {t.id: t for t in client.list_templates()}
        triage = templates["multi-agent-incident-triage"]
        cli_tpl = cli("templates", "list", *conn)
        assert cli_tpl.returncode == 0
        assert "multi-agent-incident-triage" in cli_tpl.stdout

        # 2. Publish multi-agent triage workflow and test portable export/import integrity.
        rev = client.publish_workflow("incident-triage", triage.spec)
        bundle = client.export_workflow("incident-triage", rev.revision)
        assert bundle.sha256 == rev.revision
        assert bundle.requires_approval is True
        assert "publish_report" in bundle.required_tools

        # Re-importing the authentic bundle succeeds idempotently.
        reimported = client.import_workflow(bundle)
        assert reimported.revision == rev.revision

        # Tampered bundle digest is rejected (422 bundle_digest_mismatch).
        tampered = bundle.model_dump(mode="json")
        tampered["sha256"] = "0" * 64
        with pytest.raises(AgentOSError) as err:
            client.import_workflow(tampered)
        assert err.value.status == 422 and err.value.code == "bundle_digest_mismatch"

        for change in (
            {"required_tools": []},
            {"requires_approval": False},
            {"required_model_routes": ["undeclared"]},
        ):
            with pytest.raises(AgentOSError) as altered:
                client.import_workflow(bundle.model_dump(mode="json") | change)
            assert altered.value.status == 422 and altered.value.code == "bundle_metadata_mismatch"

        # Export & import via CLI.
        bundle_file = tmp_path / "triage-bundle.json"
        exp_proc = cli("workflows", "export", "incident-triage", rev.revision, *conn)
        assert exp_proc.returncode == 0
        bundle_file.write_text(exp_proc.stdout, encoding="utf-8")
        imp_proc = cli("workflows", "import", str(bundle_file), *conn)
        assert imp_proc.returncode == 0
        assert json.loads(imp_proc.stdout)["revision"] == rev.revision

        # 3. Run multi-agent incident triage -> pauses at durable approval -> diagnose waiting.
        run = client.submit_run("incident-triage", rev.revision)
        waiting = client.wait_for_run(run.id, timeout=15.0, stop_on_approval=True)
        assert waiting.status == "waiting_approval"

        diag_wait = client.diagnose_run(waiting.id)
        assert diag_wait.outcome == "waiting_approval"
        assert diag_wait.root_cause_category == "approval_pending"
        assert len(diag_wait.pending_approvals) == 1
        assert diag_wait.recommended_fork_checkpoint_id is not None

        # 4. Deny the approval -> run fails -> diagnose root cause & fork from safe checkpoint.
        approval_id = diag_wait.pending_approvals[0]
        client.decide_approval(
            approval_id,
            "deny",
            reason="Missing rollback verification token AKIA1234567890ABCDEF",
        )
        failed = client.wait_for_run(waiting.id, timeout=15.0, stop_on_approval=False)
        assert failed.status == "failed"

        diag_fail = client.diagnose_run(failed.id)
        assert diag_fail.outcome == "failed"
        assert diag_fail.root_cause_category == "approval_denied"
        assert diag_fail.first_failing_node == "triage-signoff"
        assert diag_fail.first_error_code == "approval_denied"
        assert diag_fail.recommended_fork_checkpoint_id is not None
        assert len(diag_fail.remediations) >= 2

        # 5. Export sanitized flight recorder bundle (secret in approval reason MUST be redacted).
        recorder = client.export_flight_recorder(failed.id)
        assert recorder.bundle_version == 1
        assert len(recorder.sha256) == 64
        assert recorder.diagnosis.root_cause_category == "approval_denied"
        assert len(recorder.steps) == 8
        assert len(recorder.events) >= 1
        recorder_json = recorder.model_dump_json()
        assert "AKIA1234567890ABCDEF" not in recorder_json
        assert "[REDACTED:aws_access_key]" in recorder_json

        # Verify CLI diagnose & flight-recorder commands.
        cli_diag = cli("runs", "diagnose", failed.id, *conn)
        assert cli_diag.returncode == 0
        assert json.loads(cli_diag.stdout)["root_cause_category"] == "approval_denied"
        cli_rec = cli("runs", "flight-recorder", failed.id, *conn)
        assert cli_rec.returncode == 0
        assert "AKIA1234567890ABCDEF" not in cli_rec.stdout

        # 6. Fork from the recommended pre-gate checkpoint, approve, and complete cleanly!
        forked = client.fork_checkpoint(diag_fail.recommended_fork_checkpoint_id)
        fork_wait = client.wait_for_run(forked.id, timeout=15.0, stop_on_approval=True)
        assert fork_wait.status == "waiting_approval"
        new_apprs = [a for a in client.list_approvals("pending") if a.run_id == fork_wait.id]
        assert len(new_apprs) == 1
        client.decide_approval(new_apprs[0].id, "approve", reason="Rollback steps verified")
        fork_done = client.wait_for_run(fork_wait.id, timeout=15.0, stop_on_approval=False)
        assert fork_done.status == "succeeded"

        diag_ok = client.diagnose_run(fork_done.id)
        assert diag_ok.outcome == "healthy"
        assert diag_ok.root_cause_category == "healthy"
        assert len(client.list_artifacts(run_id=fork_done.id)) == 1

        # 7. Token preflight estimator detects JSON compaction savings & high output holds.
        pretty_json = json.dumps({"summary": "release notes", "items": ["a", "b", "c"]}, indent=4)
        est = client.estimate_tokens(
            TokenEstimateRequest(prompt=pretty_json, max_output_tokens=2048)
        )
        assert est.potential_savings_bytes > 0
        assert any("Minifying embedded JSON" in h for h in est.hints)
        assert any("max_output_tokens" in h for h in est.hints)

        cli_est = cli("models", "estimate", "--prompt", pretty_json, *conn)
        assert cli_est.returncode == 0
        assert json.loads(cli_est.stdout)["potential_savings_bytes"] > 0
