"""Phase 7 observability: offline evaluations, regression comparison, OTLP traces, and metrics."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest
from agentos.observability import EvalSuiteRequest
from agentos_server.fixture import ChecklistModel
from agentos_server.fixture_worker import run_one
from agentos_server.observability import (
    EvalRepository,
    ObservabilityError,
    TraceRepository,
    collect_metrics,
)
from pydantic import ValidationError
from test_local_foundation import cli, get, request, server
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine
from test_scheduler import submit
from test_workflow_http import EXAMPLE

pytestmark = pytest.mark.evaluation_observability


@pytest.mark.asyncio
async def test_eval_suite_comparison_traces_and_metrics(engine: object) -> None:
    key = await submit(engine)
    while await run_one(engine, "worker", ChecklistModel()):
        pass

    async with engine.connect() as db:  # type: ignore[attr-defined]
        spans = await TraceRepository(db, key.workspace).list_spans(run_id=key.run_id)
        assert len(spans) == 3
        assert all(span.kind == "step" and span.status == "ok" for span in spans)
        otlp = await TraceRepository(db, key.workspace).export_otlp(key.run_id)
        scope_spans = otlp["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert len(scope_spans) == 3

        metrics = await collect_metrics(db, key.workspace)
        assert metrics.runs_total == 1
        assert metrics.runs_by_status["succeeded"] == 1
        assert metrics.step_attempts_total == 3
        assert metrics.avg_step_duration_ms is not None

    # Fetch revision from run for evaluation suite.
    async with engine.connect() as db:  # type: ignore[attr-defined]
        from agentos_server.run_repository import RunRepository

        run_view = await RunRepository(db, key.workspace).get(key.run_id)
        assert run_view is not None
        revision = run_view.revision

    baseline_req = EvalSuiteRequest.model_validate_json(
        json.dumps(
            {
                "suite_name": "release-baseline",
                "workflow_id": "demo",
                "revision": revision,
                "cases": [
                    {
                        "id": "case-good",
                        "notes": "migration rollback compatibility known issues",
                        "expected_terms": {
                            "migration": True,
                            "rollback": True,
                            "compatibility": True,
                            "known issues": True,
                        },
                    },
                    {
                        "id": "case-partial",
                        "notes": "migration compatibility",
                        "expected_terms": {
                            "migration": True,
                            "rollback": False,
                            "compatibility": True,
                            "known issues": False,
                        },
                    },
                ],
            }
        )
    )
    candidate_req = EvalSuiteRequest.model_validate_json(
        json.dumps(
            {
                "suite_name": "release-candidate",
                "workflow_id": "demo",
                "revision": revision,
                "cases": [
                    {
                        "id": "case-good",
                        "notes": "migration only",
                        "expected_terms": {
                            "migration": True,
                            "rollback": True,
                            "compatibility": True,
                            "known issues": True,
                        },
                    },
                    {
                        "id": "case-partial",
                        "notes": "migration compatibility",
                        "expected_terms": {
                            "migration": True,
                            "rollback": False,
                            "compatibility": True,
                            "known issues": False,
                        },
                    },
                ],
            }
        )
    )

    async with engine.begin() as db:  # type: ignore[attr-defined]
        repo = EvalRepository(db, key.workspace)
        base_run = await repo.run_suite(baseline_req)
        cand_run = await repo.run_suite(candidate_req)
        assert base_run.score == 1.0 and base_run.passed_cases == 2
        assert cand_run.score < 1.0 and cand_run.passed_cases == 1
        diff = await repo.compare(base_run.id, cand_run.id)
        assert diff.delta < 0
        assert diff.regressed_cases == ["case-good"]
        assert diff.improved_cases == []
        for changed in ({"id": "other"}, {"expected_terms": {"migration": False}}):
            first, second = candidate_req.cases
            incompatible = await repo.run_suite(
                candidate_req.model_copy(
                    update={"cases": (first.model_copy(update=changed), second)}
                )
            )
            with pytest.raises(ObservabilityError) as exc:
                await repo.compare(base_run.id, incompatible.id)
            assert exc.value.code == "incompatible_cases" and exc.value.status == 409


def test_http_evals_traces_otlp_and_metrics(tmp_path: Path) -> None:
    profile = tmp_path / "obs"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    token = (profile / "local.token").read_text(encoding="ascii").strip()
    auth = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}

    with server(profile, tmp_path / "server.log") as port:
        assert get(port, "/api/v1/metrics")[0] == 401
        assert get(port, "/api/v1/traces")[0] == 401
        assert get(port, "/api/v1/evals/runs")[0] == 401

        rev = request(
            port,
            "POST",
            "/api/v1/workflows/release-review/revisions",
            auth,
            EXAMPLE.read_bytes(),
        )[2]["revision"]
        status, meta, _ = request(
            port,
            "POST",
            "/api/v1/runs",
            auth | {"Idempotency-Key": uuid4().hex},
            json.dumps({"workflow_id": "release-review", "revision": rev}).encode(),
        )
        assert status == 202
        run_id = meta["location"].rsplit("/", 1)[-1]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if get(port, meta["location"], auth)[2]["status"] == "succeeded":
                break
            time.sleep(0.05)

        spans = get(port, f"/api/v1/traces?run_id={run_id}", auth)[2]
        assert len(spans) == 3
        otlp_status, _, otlp = get(port, f"/api/v1/traces/{run_id}/otlp", auth)
        assert otlp_status == 200
        assert len(otlp["resourceSpans"][0]["scopeSpans"][0]["spans"]) == 3

        suite = {
            "suite_name": "smoke-eval",
            "workflow_id": "release-review",
            "revision": rev,
            "cases": [
                {
                    "id": "golden",
                    "notes": "migration rollback compatibility known issues",
                    "expected_terms": {"migration": True, "rollback": True},
                }
            ],
        }
        eval_status, _, eval_run = request(
            port, "POST", "/api/v1/evals/runs", auth, json.dumps(suite).encode()
        )
        assert eval_status == 201 and eval_run["score"] == 1.0
        assert len(get(port, "/api/v1/evals/runs", auth)[2]) == 1

        metrics = get(port, "/api/v1/metrics", auth)[2]
        assert metrics["runs_total"] == 1
        assert metrics["eval_runs_total"] == 1
        assert metrics["step_attempts_total"] == 3


def test_offline_regression_example(tmp_path):
    profile = tmp_path / "regression"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    script = Path(__file__).resolve().parents[2] / "examples/offline-regression/compare.py"
    with server(profile, tmp_path / "server.log") as port:
        command = [sys.executable, str(script), "--data-dir", str(profile), "--port", str(port)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stderr
        diff = json.loads(result.stdout)
        assert diff["baseline_score"] == 1.0 and diff["candidate_score"] == 0.5
        assert diff["regressed_cases"] == ["release-notes"]


@pytest.mark.parametrize("expected, count", [({}, 1), ({"rollback": True}, 2)])
def test_evaluations_reject_unscored_and_duplicate_cases(expected, count):
    case = {"id": "one", "notes": "rollback", "expected_terms": expected}
    suite = {
        "suite_name": "release",
        "workflow_id": "review",
        "revision": "a" * 64,
        "cases": [case] * count,
    }
    with pytest.raises(ValidationError) as exc:
        EvalSuiteRequest.model_validate_json(json.dumps(suite))
    assert {error["loc"][0] for error in exc.value.errors()} == {"cases"}
