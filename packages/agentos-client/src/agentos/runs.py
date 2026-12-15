"""AgentOS v1 fixture run and event contracts."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from agentos.workflows import ResourceId, RevisionId

RunStatus = Literal["queued", "running", "waiting_approval", "succeeded", "failed", "cancelled"]
RunEventType = Literal[
    "run.queued",
    "run.succeeded",
    "run.failed",
    "run.cancelled",
    "step.claimed",
    "step.expired",
    "step.succeeded",
    "step.failed",
    "step.retry",
    "step.skipped",
    "approval.requested",
    "approval.approved",
    "approval.denied",
    "approval.expired",
]


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    workflow_id: ResourceId
    revision: RevisionId


class Finding(BaseModel):
    agent_id: ResourceId
    term: str
    present: bool


class FixtureResult(BaseModel):
    findings: list[Finding]
    model_calls: int
    failures: dict[str, str] = {}
    tool_calls: int = 0
    cost_usd: Literal["0"] = "0"


class RunView(BaseModel):
    id: str
    workflow_id: ResourceId
    revision: RevisionId
    status: RunStatus
    result: FixtureResult | None = None
    error_code: str | None = None


class RunEvent(BaseModel):
    node_id: str | None = None
    fence: int | None = None
    event_id: str
    schema_version: Literal[1] = 1
    type: RunEventType
    workspace_id: str
    run_id: str
    run_seq: int
    timestamp: str
    correlation_id: str


class AttemptView(BaseModel):
    fence: int
    status: str
    model_calls: int
    tool_calls: int
    started_at: int
    finished_at: int | None
    error_code: str | None


class StepView(BaseModel):
    node_id: ResourceId
    status: str
    attempts: list[AttemptView] = []
    error_code: str | None
    result: FixtureResult | None
