"""AgentOS v1 fixture run and event contracts."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from agentos.workflows import ResourceId, RevisionId

RunStatus = Literal["queued", "succeeded", "failed", "cancelled"]
RunEventType = Literal["run.queued", "run.succeeded", "run.failed", "run.cancelled"]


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
    cost_usd: Literal["0"] = "0"


class RunView(BaseModel):
    id: str
    workflow_id: ResourceId
    revision: RevisionId
    status: RunStatus
    result: FixtureResult | None = None
    error_code: str | None = None


class RunEvent(BaseModel):
    event_id: str
    schema_version: Literal[1] = 1
    type: RunEventType
    workspace_id: str
    run_id: str
    run_seq: int
    timestamp: str
    correlation_id: str
