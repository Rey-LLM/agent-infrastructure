"""Evaluation harness, OpenTelemetry-compatible tracing, and workspace analytics."""

from __future__ import annotations

import time
from typing import Any, Literal
from uuid import uuid4

from agentos.observability import (
    EvalCaseResult,
    EvalComparisonView,
    EvalRunView,
    EvalSuiteRequest,
    SpanView,
    WorkspaceMetrics,
)
from agentos.runs import FixtureResult
from agentos.tools import ToolOutput
from agentos.workflows import Approval, FixtureAgent, Join
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from agentos_server.database import (
    approvals,
    attempts,
    eval_runs,
    model_attempts,
    runs,
    tool_operations,
    trace_spans,
    workspace_artifacts,
)
from agentos_server.fixture import ChecklistModel, StepFailure, evaluate
from agentos_server.guards import redact_secrets, sanitize_attributes
from agentos_server.scheduler import now_ms
from agentos_server.workflow import compile_workflow
from agentos_server.workflow_repository import WorkflowRepository


class ObservabilityError(ValueError):
    def __init__(self, code: str, title: str, status: int = 404) -> None:
        super().__init__(title)
        self.code = code
        self.title = title
        self.status = status


class _EvalApprovals:
    def authorized(self, node: Approval) -> bool:
        return node.mode == "durable"


class TraceRepository:
    def __init__(self, db: AsyncConnection, workspace_id: str) -> None:
        self._db = db
        self._workspace = workspace_id

    async def record_span(
        self,
        *,
        trace_id: str,
        name: str,
        kind: Literal["workflow", "step", "tool", "model", "approval", "eval"],
        status: Literal["ok", "error", "unset"],
        started_at: int,
        ended_at: int,
        run_id: str | None = None,
        node_id: str | None = None,
        parent_span_id: str | None = None,
        attributes: dict[str, str | int | bool] | None = None,
    ) -> SpanView:
        span_id = uuid4().hex[:16]
        duration_ms = max(0, ended_at - started_at)
        name = redact_secrets(name)
        clean_attrs = sanitize_attributes(dict(attributes or {}))
        await self._db.execute(
            trace_spans.insert().values(
                workspace_id=self._workspace,
                span_id=span_id,
                trace_id=trace_id,
                parent_span_id=parent_span_id,
                run_id=run_id,
                node_id=node_id,
                name=name[:128],
                kind=kind,
                status=status,
                started_at=started_at,
                ended_at=ended_at,
                duration_ms=duration_ms,
                attributes=clean_attrs,
            )
        )
        return SpanView(
            trace_id=trace_id,
            span_id=span_id,
            parent_span_id=parent_span_id,
            workspace_id=self._workspace,
            run_id=run_id,
            node_id=node_id,
            name=name[:128],
            kind=kind,
            status=status,
            started_at=started_at,
            ended_at=ended_at,
            duration_ms=duration_ms,
            attributes=clean_attrs,
        )

    async def list_spans(
        self,
        *,
        run_id: str | None = None,
        trace_id: str | None = None,
        limit: int = 200,
    ) -> list[SpanView]:
        stmt = select(trace_spans).where(trace_spans.c.workspace_id == self._workspace)
        if run_id is not None:
            stmt = stmt.where(trace_spans.c.run_id == run_id)
        if trace_id is not None:
            stmt = stmt.where(trace_spans.c.trace_id == trace_id)
        stmt = stmt.order_by(trace_spans.c.started_at, trace_spans.c.span_id).limit(
            max(1, min(limit, 500))
        )
        rows = (await self._db.execute(stmt)).mappings()
        return [
            SpanView.model_validate(
                dict(row)
                | {
                    "attributes": sanitize_attributes(row["attributes"]),
                    "name": redact_secrets(row["name"]),
                }
            )
            for row in rows
        ]

    async def export_otlp(self, trace_id: str) -> dict[str, Any]:
        spans = await self.list_spans(trace_id=trace_id, limit=500)
        if not spans:
            raise ObservabilityError("not_found", "Trace not found", 404)
        otlp_spans: list[dict[str, Any]] = []
        for span in spans:
            attrs = []
            for key, value in sorted(span.attributes.items()):
                if isinstance(value, bool):
                    val: dict[str, Any] = {"boolValue": value}
                elif isinstance(value, int):
                    val = {"intValue": str(value)}
                else:
                    val = {"stringValue": str(value)}
                attrs.append({"key": key, "value": val})
            attrs.append({"key": "agentos.kind", "value": {"stringValue": span.kind}})
            if span.run_id:
                attrs.append({"key": "agentos.run_id", "value": {"stringValue": span.run_id}})
            if span.node_id:
                attrs.append({"key": "agentos.node_id", "value": {"stringValue": span.node_id}})
            status_code = 1 if span.status == "ok" else (2 if span.status == "error" else 0)
            entry: dict[str, Any] = {
                "traceId": span.trace_id,
                "spanId": span.span_id,
                "name": span.name,
                "kind": 1,
                "startTimeUnixNano": str(span.started_at * 1_000_000),
                "endTimeUnixNano": str(span.ended_at * 1_000_000),
                "attributes": attrs,
                "status": {"code": status_code},
            }
            if span.parent_span_id:
                entry["parentSpanId"] = span.parent_span_id
            otlp_spans.append(entry)
        return {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "service.name", "value": {"stringValue": "agentos"}},
                            {
                                "key": "agentos.workspace_id",
                                "value": {"stringValue": self._workspace},
                            },
                        ]
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": "agentos.observability", "version": "1"},
                            "spans": otlp_spans,
                        }
                    ],
                }
            ]
        }


async def collect_metrics(db: AsyncConnection, workspace_id: str) -> WorkspaceMetrics:
    run_rows = (
        await db.execute(
            select(runs.c.status, func.count())
            .where(runs.c.workspace_id == workspace_id)
            .group_by(runs.c.status)
        )
    ).all()
    runs_by_status = {str(status): int(count) for status, count in run_rows}
    runs_total = sum(runs_by_status.values())

    attempt_row = (
        await db.execute(
            select(
                func.count(attempts.c.fence),
                func.count().filter(attempts.c.status.in_(("failed", "expired"))),
                func.avg(attempts.c.finished_at - attempts.c.started_at).filter(
                    attempts.c.finished_at.is_not(None)
                ),
            ).where(attempts.c.workspace_id == workspace_id)
        )
    ).one()
    attempt_total = int(attempt_row[0] or 0)
    attempt_failed = int(attempt_row[1] or 0)
    avg_step_duration_ms = round(float(attempt_row[2]), 2) if attempt_row[2] is not None else None

    tool_rows = (
        await db.execute(
            select(tool_operations.c.state, func.count())
            .where(tool_operations.c.workspace_id == workspace_id)
            .group_by(tool_operations.c.state)
        )
    ).all()
    tool_by_state = {str(state): int(count) for state, count in tool_rows}
    tool_total = sum(tool_by_state.values())

    approval_rows = (
        await db.execute(
            select(approvals.c.status, func.count())
            .where(approvals.c.workspace_id == workspace_id)
            .group_by(approvals.c.status)
        )
    ).all()
    approvals_by_status = {str(status): int(count) for status, count in approval_rows}

    artifacts_total = int(
        await db.scalar(
            select(func.count())
            .select_from(workspace_artifacts)
            .where(workspace_artifacts.c.workspace_id == workspace_id)
        )
        or 0
    )
    eval_total = int(
        await db.scalar(
            select(func.count())
            .select_from(eval_runs)
            .where(eval_runs.c.workspace_id == workspace_id)
        )
        or 0
    )

    unit = 1_000_000_000
    model_row = (
        await db.execute(
            select(
                func.count(model_attempts.c.id),
                func.coalesce(func.sum(model_attempts.c.charged_tokens), 0),
                func.sum(model_attempts.c.charged_nanos // unit),
                func.sum(model_attempts.c.charged_nanos % unit),
                func.count(model_attempts.c.charged_nanos),
            ).where(model_attempts.c.workspace_id == workspace_id)
        )
    ).one()
    model_count = int(model_row[0] or 0)
    model_tokens = int(model_row[1] or 0)
    model_nanos: int | None = (
        int(model_row[2] or 0) * unit + int(model_row[3] or 0)
        if int(model_row[4] or 0) == model_count
        else None
    )

    return WorkspaceMetrics(
        workspace_id=workspace_id,
        runs_total=runs_total,
        runs_by_status=runs_by_status,
        step_attempts_total=attempt_total,
        step_attempts_failed=attempt_failed,
        tool_operations_total=tool_total,
        tool_operations_by_state=tool_by_state,
        approvals_by_status=approvals_by_status,
        artifacts_total=artifacts_total,
        eval_runs_total=eval_total,
        model_attempts_total=model_count,
        model_charged_tokens=model_tokens,
        model_charged_nanos=model_nanos,
        avg_step_duration_ms=avg_step_duration_ms,
    )


class EvalRepository:
    def __init__(self, db: AsyncConnection, workspace_id: str) -> None:
        self._db = db
        self._workspace = workspace_id

    async def run_suite(self, request: EvalSuiteRequest) -> EvalRunView:
        pinned = await WorkflowRepository(self._db, self._workspace).get(
            request.workflow_id, request.revision
        )
        if pinned is None:
            raise ObservabilityError("workflow_not_found", "Workflow revision not found", 404)
        plan = compile_workflow(pinned.spec)
        nodes = {node.id: node for node in pinned.spec.nodes}
        model = ChecklistModel()
        started_ms = await now_ms(self._db)
        eval_id = uuid4().hex
        case_results: list[EvalCaseResult] = []

        for case in request.cases:
            t0 = time.perf_counter()
            outputs: dict[str, FixtureResult] = {}
            statuses: dict[str, str] = {}
            for node_id in plan.execution_order:
                node = nodes[node_id]
                parents = node.depends_on
                parent_outputs = [outputs[p] for p in parents if p in outputs]
                missing = any(not f.present for out in parent_outputs for f in out.findings)
                skip = (
                    (bool(parents) and all(statuses.get(p) == "skipped" for p in parents))
                    or (node.when == "any_missing" and not missing)
                    or (node.when == "all_present" and missing)
                )
                if skip:
                    statuses[node_id] = "skipped"
                    continue
                try:
                    tool_out = (
                        ToolOutput(notes=case.notes) if isinstance(node, FixtureAgent) else None
                    )
                    res = await evaluate(
                        node,
                        parent_outputs,
                        model,
                        remaining_tools=1 if isinstance(node, FixtureAgent) else 0,
                        approvals=_EvalApprovals(),
                        tool_output=tool_out,
                    )
                    outputs[node_id] = res
                    statuses[node_id] = "succeeded"
                except StepFailure as exc:
                    statuses[node_id] = "failed"
                    children = [n for n in pinned.spec.nodes if node_id in n.depends_on]
                    if children and all(
                        isinstance(c, Join) and c.policy == "collect" for c in children
                    ):
                        outputs[node_id] = FixtureResult(
                            findings=[], model_calls=0, failures={node_id: exc.code}
                        )
                    else:
                        break
            final = outputs.get(pinned.spec.output, FixtureResult(findings=[], model_calls=0))
            actual_map = {f.term: f.present for f in final.findings}
            expected = dict(case.expected_terms)
            matched = sum(1 for k, v in expected.items() if actual_map.get(k) == v)
            case_score = round(matched / len(expected), 4)
            passed = matched == len(expected)
            elapsed_ms = max(0, int((time.perf_counter() - t0) * 1000))
            case_results.append(
                EvalCaseResult(
                    case_id=case.id,
                    passed=passed,
                    score=case_score,
                    expected=expected,
                    actual=actual_map,
                    latency_ms=elapsed_ms,
                )
            )

        ended_ms = await now_ms(self._db)
        total_cases = len(case_results)
        passed_cases = sum(1 for item in case_results if item.passed)
        avg_score = round(sum(item.score for item in case_results) / total_cases, 4)
        score_bps = int(round(avg_score * 10000))

        await self._db.execute(
            eval_runs.insert().values(
                workspace_id=self._workspace,
                id=eval_id,
                suite_name=request.suite_name,
                workflow_id=request.workflow_id,
                revision=request.revision,
                status="completed",
                total_cases=total_cases,
                passed_cases=passed_cases,
                score_bps=score_bps,
                results=[item.model_dump(mode="json") for item in case_results],
                created_at=started_ms,
            )
        )
        await TraceRepository(self._db, self._workspace).record_span(
            trace_id=eval_id,
            name=f"eval:{request.suite_name}",
            kind="eval",
            status="ok" if passed_cases == total_cases else "error",
            started_at=started_ms,
            ended_at=ended_ms,
            attributes={
                "suite_name": request.suite_name,
                "workflow_id": request.workflow_id,
                "total_cases": total_cases,
                "passed_cases": passed_cases,
                "score_bps": score_bps,
            },
        )
        return EvalRunView(
            id=eval_id,
            workspace_id=self._workspace,
            suite_name=request.suite_name,
            workflow_id=request.workflow_id,
            revision=request.revision,
            status="completed",
            total_cases=total_cases,
            passed_cases=passed_cases,
            score=round(score_bps / 10000, 4),
            created_at=started_ms,
            results=case_results,
        )

    @staticmethod
    def _row_to_view(row: dict[str, Any]) -> EvalRunView:
        return EvalRunView(
            id=str(row["id"]),
            workspace_id=str(row["workspace_id"]),
            suite_name=str(row["suite_name"]),
            workflow_id=str(row["workflow_id"]),
            revision=str(row["revision"]),
            status=row["status"],
            total_cases=int(row["total_cases"]),
            passed_cases=int(row["passed_cases"]),
            score=round(int(row["score_bps"]) / 10000, 4),
            created_at=int(row["created_at"]),
            results=[EvalCaseResult.model_validate(item) for item in row["results"]],
        )

    async def list(self) -> list[EvalRunView]:
        rows = (
            await self._db.execute(
                select(eval_runs)
                .where(eval_runs.c.workspace_id == self._workspace)
                .order_by(eval_runs.c.created_at.desc(), eval_runs.c.id)
            )
        ).mappings()
        return [self._row_to_view(dict(row)) for row in rows]

    async def get(self, eval_id: str) -> EvalRunView | None:
        row = (
            (
                await self._db.execute(
                    select(eval_runs).where(
                        eval_runs.c.workspace_id == self._workspace,
                        eval_runs.c.id == eval_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return self._row_to_view(dict(row)) if row is not None else None

    async def compare(self, baseline_id: str, candidate_id: str) -> EvalComparisonView:
        baseline = await self.get(baseline_id)
        candidate = await self.get(candidate_id)
        if baseline is None or candidate is None:
            raise ObservabilityError("not_found", "Evaluation run not found", 404)

        def expectations(run: EvalRunView) -> dict[str, dict[str, bool]]:
            return {item.case_id: item.expected for item in run.results}

        criteria = expectations(baseline)
        if (
            len(criteria) != len(baseline.results)
            or len(criteria) != len(candidate.results)
            or not criteria
            or not all(criteria.values())
            or criteria != expectations(candidate)
        ):
            raise ObservabilityError(
                "incompatible_cases", "Compare the same case IDs and expected findings", 409
            )
        base_map = {item.case_id: item.score for item in baseline.results}
        cand_map = {item.case_id: item.score for item in candidate.results}
        regressed = sorted(
            cid for cid in set(base_map) & set(cand_map) if cand_map[cid] < base_map[cid]
        )
        improved = sorted(
            cid for cid in set(base_map) & set(cand_map) if cand_map[cid] > base_map[cid]
        )
        return EvalComparisonView(
            baseline_id=baseline.id,
            candidate_id=candidate.id,
            baseline_score=baseline.score,
            candidate_score=candidate.score,
            delta=round(candidate.score - baseline.score, 4),
            regressed_cases=regressed,
            improved_cases=improved,
        )
