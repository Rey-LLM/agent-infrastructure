"""Public v1 checkpoint, offline replay, and recurring schedule contracts."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from agentos.models import StrictInput
from agentos.runs import Finding, FixtureResult
from agentos.workflows import ResourceId, RevisionId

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
