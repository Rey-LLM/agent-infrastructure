"""Public v1 evaluation harness, structured tracing, and workspace metrics contracts."""

from typing import Annotated, Literal

from pydantic import Field, field_validator

from agentos.models import StrictInput
from agentos.workflows import ResourceId, RevisionId


class EvalCase(StrictInput):
    id: ResourceId
    notes: Annotated[str, Field(min_length=1, max_length=4096)]
    expected_terms: Annotated[
        dict[Annotated[str, Field(min_length=1, max_length=80, pattern=r"\S")], bool],
        Field(min_length=1),
    ]


class EvalSuiteRequest(StrictInput):
    suite_name: ResourceId
    workflow_id: ResourceId
    revision: RevisionId
    cases: Annotated[tuple[EvalCase, ...], Field(min_length=1, max_length=32)]

    @field_validator("cases")
    @classmethod
    def unique_cases(cls, cases: tuple[EvalCase, ...]) -> tuple[EvalCase, ...]:
        if len({case.id for case in cases}) != len(cases):
            raise ValueError("Each evaluation case needs a distinct ID")
        return cases


class EvalCaseResult(StrictInput):
    case_id: ResourceId
    passed: bool
    score: float
    expected: dict[str, bool]
    actual: dict[str, bool]
    latency_ms: int


class EvalRunView(StrictInput):
    id: str
    workspace_id: ResourceId
    suite_name: ResourceId
    workflow_id: ResourceId
    revision: RevisionId
    status: Literal["completed", "failed"]
    total_cases: int
    passed_cases: int
    score: float
    created_at: int
    results: list[EvalCaseResult]


class EvalComparisonView(StrictInput):
    baseline_id: str
    candidate_id: str
    baseline_score: float
    candidate_score: float
    delta: float
    regressed_cases: list[str]
    improved_cases: list[str]


class SpanView(StrictInput):
    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    workspace_id: ResourceId
    run_id: str | None = None
    node_id: ResourceId | None = None
    name: str
    kind: Literal["workflow", "step", "tool", "model", "approval", "eval"]
    status: Literal["ok", "error", "unset"]
    started_at: int
    ended_at: int
    duration_ms: int
    attributes: dict[str, str | int | bool] = {}


class WorkspaceMetrics(StrictInput):
    workspace_id: ResourceId
    runs_total: int
    runs_by_status: dict[str, int]
    step_attempts_total: int
    step_attempts_failed: int
    tool_operations_total: int
    tool_operations_by_state: dict[str, int]
    approvals_by_status: dict[str, int]
    artifacts_total: int
    eval_runs_total: int
    model_attempts_total: int
    model_charged_tokens: int
    model_charged_nanos: int | None
    avg_step_duration_ms: float | None
