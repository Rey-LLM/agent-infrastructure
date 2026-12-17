"""AgentOS v1 Multi-Agent Teams contracts."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, model_validator

from agentos.agents import AgentExecutionMode, ToolCallTrace
from agentos.models import Scalar, StrictInput
from agentos.workflows import ResourceId, RevisionId

TeamPattern = Literal[
    "supervisor_specialist",
    "sequential",
    "parallel",
    "researcher_reviewer",
    "developer_tester",
    "planner_executor",
]
ContextIsolationMode = Literal[
    "isolated",
    "handoff_only",
    "shared_read_only",
    "shared_scoped",
]
TeamMemberRole = Literal[
    "supervisor",
    "specialist",
    "researcher",
    "reviewer",
    "developer",
    "tester",
    "planner",
    "executor",
    "worker",
]
TeamRunStatus = Literal[
    "queued",
    "running",
    "waiting_approval",
    "succeeded",
    "failed",
    "cancelled",
]


class TeamMemberSpec(StrictInput):
    member_id: ResourceId
    agent_id: ResourceId
    agent_revision: RevisionId | None = None
    role: TeamMemberRole
    can_delegate_to: Annotated[tuple[ResourceId, ...], Field(max_length=7)] = ()
    context_keys_read: Annotated[tuple[ResourceId, ...], Field(max_length=12)] = ()
    context_keys_write: Annotated[tuple[ResourceId, ...], Field(max_length=12)] = ()
    max_steps: Annotated[int, Field(ge=1, le=6)] = 3


class TeamBudgetPolicy(StrictInput):
    max_total_calls: Annotated[int, Field(ge=1, le=32)] = 12
    max_total_tokens: Annotated[int, Field(ge=256, le=2_000_000)] = 16384
    max_total_cost_nanos: Annotated[int, Field(ge=0, le=10**15)] | None = 0
    max_delegation_depth: Annotated[int, Field(ge=1, le=6)] = 3
    max_handoffs: Annotated[int, Field(ge=1, le=24)] = 12
    timeout_seconds: Annotated[int, Field(ge=5, le=600)] = 120


class TeamSpec(StrictInput):
    schema_version: Annotated[int, Field(ge=1, le=1)] = 1
    name: Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")]
    description: Annotated[str, Field(max_length=512)] = ""
    pattern: TeamPattern
    members: Annotated[tuple[TeamMemberSpec, ...], Field(min_length=2, max_length=8)]
    context_isolation: ContextIsolationMode = "handoff_only"
    require_approval_on_final: bool = False
    allow_paid: bool = False
    budget: TeamBudgetPolicy = TeamBudgetPolicy()

    @model_validator(mode="after")
    def validate_team(self) -> Self:
        ids = [m.member_id for m in self.members]
        if len(set(ids)) != len(ids):
            raise ValueError("Team member_id values must be unique")
        id_set = set(ids)
        for member in self.members:
            if len(set(member.can_delegate_to)) != len(member.can_delegate_to):
                raise ValueError("Delegation targets must be unique")
            for target in member.can_delegate_to:
                if target == member.member_id:
                    raise ValueError("A team member cannot delegate to itself")
                if target not in id_set:
                    raise ValueError(f"Unknown delegation target '{target}'")
        roles = [m.role for m in self.members]
        if self.pattern == "supervisor_specialist":
            if roles.count("supervisor") != 1 or not any(r == "specialist" for r in roles):
                raise ValueError(
                    "supervisor_specialist requires exactly 1 supervisor and >=1 specialist"
                )
        elif self.pattern == "researcher_reviewer":
            if "researcher" not in roles or "reviewer" not in roles:
                raise ValueError("researcher_reviewer requires researcher and reviewer roles")
        elif self.pattern == "developer_tester":
            if "developer" not in roles or "tester" not in roles:
                raise ValueError("developer_tester requires developer and tester roles")
        elif self.pattern == "planner_executor":
            if "planner" not in roles or "executor" not in roles:
                raise ValueError("planner_executor requires planner and executor roles")
        return self


class TeamRevision(BaseModel):
    team_id: ResourceId
    revision: RevisionId
    version: int
    created_by: str
    created_at: int
    spec: TeamSpec


class TeamSummary(BaseModel):
    team_id: ResourceId
    revision: RevisionId
    version: int
    name: str
    description: str
    pattern: TeamPattern
    member_count: int
    context_isolation: ContextIsolationMode
    require_approval_on_final: bool
    allow_paid: bool
    created_at: int


class TeamRunRequest(StrictInput):
    team_id: ResourceId
    team_revision: RevisionId | None = None
    task: Annotated[str, Field(min_length=1, max_length=8192, pattern=r"\S")]
    initial_context: Annotated[dict[ResourceId, Scalar], Field(max_length=16)] = Field(
        default_factory=dict
    )


class TeamApprovalDecision(StrictInput):
    decision: Literal["approve", "deny"]
    reason: Annotated[str, Field(max_length=256)] | None = None


class TeamHandoffRecord(BaseModel):
    seq: int
    from_member: str
    to_member: str
    agent_id: ResourceId
    agent_revision: RevisionId
    role: str
    depth: int
    status: Literal["succeeded", "failed", "blocked", "waiting_approval", "cancelled"]
    execution_mode: AgentExecutionMode
    task_summary: str
    output_summary: str | None = None
    context_keys_written: list[str] = []
    tool_calls: list[ToolCallTrace] = []
    provider: str | None = None
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    charged_nanos: int | None = None
    elapsed_ms: int = 0
    error_code: str | None = None
    started_at: int
    finished_at: int | None = None


class TeamRunView(BaseModel):
    id: str
    workspace_id: ResourceId
    team_id: ResourceId
    team_revision: RevisionId
    actor_id: str
    status: TeamRunStatus
    execution_mode: Literal["offline_demo", "model_gateway", "mixed"]
    task: str
    budget_calls_limit: int
    budget_tokens_limit: int
    budget_cost_nanos_limit: int | None = None
    calls_used: int = 0
    tokens_used: int = 0
    cost_nanos_used: int | None = 0
    max_delegation_depth: int
    max_handoffs: int
    shared_context: dict[str, Scalar] = {}
    handoffs: list[TeamHandoffRecord] = []
    final_output: str | None = None
    error_code: str | None = None
    created_at: int
    finished_at: int | None = None
