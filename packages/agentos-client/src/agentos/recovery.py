"""Public v1 checkpoint, offline replay, and recurring schedule contracts."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from agentos.models import StrictInput
from agentos.observability import SpanView
from agentos.runs import Finding, FixtureResult, RunEvent, RunView, StepView
from agentos.security import ApprovalRequestView
from agentos.tools import ToolOperation
from agentos.workflows import ResourceId, RevisionId, WorkflowSpec

ScheduleStatus = Literal["active", "paused", "completed", "cancelled"]
CronExpr = Annotated[str, Field(min_length=9, max_length=64, pattern=r"^[0-9*/,\- ]+$")]


class CheckpointView(StrictInput):
    id: str
    workspace_id: ResourceId
    run_id: str
    node_id: ResourceId
    fence: int
    status: str
    step_states: dict[str, str]
    step_outputs: dict[str, FixtureResult]
    created_at: int


class ReplayDiff(StrictInput):
    node_id: ResourceId
    recorded_findings: list[Finding]
    replayed_findings: list[Finding]
    matched: bool
    reason: str | None = None
    recorded_status: str | None = None
    replayed_status: str | None = None


class ReplayResult(StrictInput):
    run_id: str
    workflow_id: ResourceId
    revision: RevisionId
    deterministic: bool
    comparison: Literal["match", "different", "incomplete"] = "incomplete"
    steps_replayed: int
    side_effects_suppressed: int
    recorded_status: str
    diffs: list[ReplayDiff]
    replayed_findings: list[Finding]


class ScheduleCreate(StrictInput):
    name: ResourceId
    workflow_id: ResourceId
    revision: RevisionId
    interval_seconds: Annotated[int, Field(ge=1, le=2_592_000)] | None = None
    cron: CronExpr | None = None
    max_runs: Annotated[int, Field(ge=1, le=10_000)] | None = None
    enabled: bool = True

    @model_validator(mode="after")
    def _validate_cadence(self) -> "ScheduleCreate":
        if (self.interval_seconds is None) == (self.cron is None):
            raise ValueError("Specify exactly one of interval_seconds or cron")
        return self


class ScheduleView(StrictInput):
    id: str
    workspace_id: ResourceId
    name: ResourceId
    workflow_id: ResourceId
    revision: RevisionId
    interval_seconds: int | None = None
    cron: str | None = None
    status: ScheduleStatus
    run_count: int
    max_runs: int | None
    next_run_at: int
    last_run_id: str | None
    created_at: int


class NodeDiagnostic(StrictInput):
    node_id: ResourceId
    kind: str
    status: str
    attempts: int
    duration_ms: int
    error_code: str | None = None
    tool_state: str | None = None
    has_checkpoint: bool = False


class RunDiagnosis(StrictInput):
    run_id: str
    workflow_id: ResourceId
    revision: RevisionId
    status: str
    outcome: Literal["healthy", "failed", "waiting_approval", "cancelled", "active"]
    root_cause_category: str
    first_failing_node: ResourceId | None = None
    first_error_code: str | None = None
    total_duration_ms: int
    total_attempts: int
    retried_steps: int
    total_model_calls: int
    total_tool_calls: int
    pending_approvals: tuple[str, ...] = ()
    recommended_fork_checkpoint_id: str | None = None
    summary: str
    remediations: tuple[str, ...] = ()
    node_timeline: tuple[NodeDiagnostic, ...] = ()


class FlightRecorderBundle(StrictInput):
    bundle_version: Literal[1] = 1
    exported_at: int
    workspace_id: ResourceId
    sha256: RevisionId
    run: RunView
    workflow_spec: WorkflowSpec
    diagnosis: RunDiagnosis
    steps: tuple[StepView, ...] = ()
    events: tuple[RunEvent, ...] = ()
    tools: tuple[ToolOperation, ...] = ()
    approvals: tuple[ApprovalRequestView, ...] = ()
    checkpoints: tuple[CheckpointView, ...] = ()
    traces: tuple[SpanView, ...] = ()
