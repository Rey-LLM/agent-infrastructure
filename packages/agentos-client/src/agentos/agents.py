"""AgentOS v1 Agent Studio, Playground, and Agent Template contracts."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, model_validator

from agentos.models import ObjectSpec, Scalar, StrictInput
from agentos.workflows import (
    McpToolName,
    PluginName,
    ResourceId,
    RevisionId,
    RoutingMode,
)

AgentExecutionMode = Literal["offline_demo", "model_gateway"]
AgentCapability = Literal[
    "read",
    "local_marker",
    "workspace_artifact",
    "memory_read",
    "memory_write",
    "structured_output",
    "tool_calling",
]
AgentToolRef = Literal["read_notes", "mark_review", "publish_report"] | PluginName | McpToolName
TurnStatus = Literal["running", "waiting_approval", "succeeded", "failed", "cancelled"]


class AgentMemoryConfig(StrictInput):
    enabled: bool = False
    mode: Literal["lexical", "vector"] = "lexical"
    max_results: Annotated[int, Field(ge=1, le=10)] = 3
    auto_save_summary: bool = False
    default_query: Annotated[str, Field(min_length=1, max_length=256, pattern=r"\w")] | None = None


class AgentApprovalPolicy(StrictInput):
    require_approval: bool = False
    approval_tools: Annotated[tuple[AgentToolRef, ...], Field(max_length=8)] = ()
    ttl_seconds: Annotated[int, Field(ge=1, le=86400)] = 3600


class AgentBudgetPolicy(StrictInput):
    max_tokens_per_run: Annotated[int, Field(ge=64, le=2_000_000)] = 4096
    max_cost_nanos_per_run: Annotated[int, Field(ge=0, le=10**15)] | None = 0
    max_tool_calls: Annotated[int, Field(ge=0, le=8)] = 2
    max_steps: Annotated[int, Field(ge=1, le=12)] = 4
    timeout_seconds: Annotated[int, Field(ge=5, le=300)] = 60


class AgentSpec(StrictInput):
    schema_version: Annotated[int, Field(ge=1, le=1)] = 1
    name: Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")]
    description: Annotated[str, Field(max_length=512)] = ""
    role: Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")]
    instructions: Annotated[str, Field(min_length=1, max_length=8192, pattern=r"\S")]
    execution_mode: AgentExecutionMode = "offline_demo"
    model_route: ResourceId | None = None
    provider_override: ResourceId | None = None
    routing_mode: RoutingMode = "free_only"
    allow_paid: bool = False
    temperature: Annotated[float, Field(ge=0.0, le=2.0)] | None = None
    max_context_tokens: Annotated[int, Field(ge=256, le=2_000_000)] | None = None
    max_output_tokens: Annotated[int, Field(ge=16, le=8192)] = 512
    memory: AgentMemoryConfig = AgentMemoryConfig()
    tools: Annotated[tuple[AgentToolRef, ...], Field(max_length=8)] = ()
    tool_revisions: Annotated[dict[str, RevisionId], Field(max_length=8)] = Field(
        default_factory=dict
    )
    capabilities: Annotated[tuple[AgentCapability, ...], Field(min_length=1, max_length=7)] = (
        "read",
    )
    approval: AgentApprovalPolicy = AgentApprovalPolicy()
    budget: AgentBudgetPolicy = AgentBudgetPolicy()
    structured_output: ObjectSpec | None = None
    tags: Annotated[
        tuple[Annotated[str, Field(min_length=1, max_length=32)], ...], Field(max_length=8)
    ] = ()

    @model_validator(mode="after")
    def validate_agent(self) -> Self:
        if len(set(self.tools)) != len(self.tools):
            raise ValueError("Agent tool declarations must be unique")
        if len(set(self.capabilities)) != len(self.capabilities):
            raise ValueError("Agent capabilities must be unique")
        if self.execution_mode == "model_gateway" and not self.model_route:
            raise ValueError("model_gateway execution requires a configured model_route")
        if self.provider_override and not self.model_route:
            raise ValueError("provider_override requires a configured model_route")
        for tool in self.tools:
            if tool.startswith(("plugin_", "mcp_")) and tool not in self.tool_revisions:
                raise ValueError(f"Pin the approved manifest digest for {tool} in tool_revisions")
        for pinned in self.tool_revisions:
            if pinned not in self.tools:
                raise ValueError("Every tool_revisions entry must match a declared tool")
        if "publish_report" in self.tools and "workspace_artifact" not in self.capabilities:
            raise ValueError("publish_report requires workspace_artifact capability")
        if "mark_review" in self.tools and "local_marker" not in self.capabilities:
            raise ValueError("mark_review requires local_marker capability")
        if self.structured_output is not None and "structured_output" not in self.capabilities:
            raise ValueError("structured_output requires structured_output capability")
        if self.memory.enabled and "memory_read" not in self.capabilities:
            raise ValueError("Persistent memory requires memory_read capability")
        if self.memory.auto_save_summary and "memory_write" not in self.capabilities:
            raise ValueError("auto_save_summary requires memory_write capability")
        if self.tools and self.budget.max_tool_calls == 0:
            raise ValueError("Agents declaring tools must allow at least 1 tool call")
        return self


class AgentRevision(BaseModel):
    agent_id: ResourceId
    revision: RevisionId
    version: int
    created_by: str
    created_at: int
    spec: AgentSpec


class AgentSummary(BaseModel):
    agent_id: ResourceId
    revision: RevisionId
    version: int
    name: str
    role: str
    description: str
    execution_mode: AgentExecutionMode
    model_route: ResourceId | None = None
    routing_mode: RoutingMode
    allow_paid: bool
    tool_count: int
    memory_enabled: bool
    requires_approval: bool
    created_at: int


class AgentDuplicateRequest(StrictInput):
    new_agent_id: ResourceId
    new_name: Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")] | None = None


class PortableAgentBundle(StrictInput):
    bundle_version: Literal[1] = 1
    agent_id: ResourceId
    revision: RevisionId
    sha256: RevisionId
    required_tools: tuple[str, ...] = ()
    required_model_routes: tuple[ResourceId, ...] = ()
    requires_approval: bool = False
    spec: AgentSpec


class A2ASkill(BaseModel):
    id: str
    name: str
    description: str
    tags: list[str] = []


class A2AAgentCard(BaseModel):
    """Standards-aligned Agent-to-Agent (A2A) discovery card without credentials."""

    protocol_version: Literal["0.2"] = "0.2"
    name: str
    description: str
    version: str
    capabilities: dict[str, bool]
    default_input_modes: list[str] = ["text/plain", "application/json"]
    default_output_modes: list[str] = ["text/plain", "application/json"]
    skills: list[A2ASkill] = []
    security_note: str = (
        "Local AgentOS workspace bearer/JWT authentication required; no secrets embedded."
    )
    agentos_metadata: dict[str, Scalar] = {}


# Playground contracts


class PlaygroundSessionCreate(StrictInput):
    agent_id: ResourceId
    agent_revision: RevisionId | None = None
    title: Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")] | None = None
    state_session_id: ResourceId | None = None


class PlaygroundTurnRequest(StrictInput):
    message: Annotated[str, Field(min_length=1, max_length=8192, pattern=r"\S")]
    memory_query: Annotated[str, Field(min_length=1, max_length=256, pattern=r"\w")] | None = None
    execution_mode_override: AgentExecutionMode | None = None
    routing_mode_override: RoutingMode | None = None
    max_cost_nanos_override: Annotated[int, Field(ge=0, le=10**15)] | None = None


class PlaygroundApprovalRequest(StrictInput):
    decision: Literal["approve", "deny"]
    reason: Annotated[str, Field(max_length=256)] | None = None


class ToolCallTrace(BaseModel):
    call_id: str
    tool: str
    effect: str
    state: Literal["succeeded", "failed", "denied", "waiting_approval", "cancelled"]
    arguments: dict[str, Scalar] = {}
    output_preview: str | None = None
    output_digest: str | None = None
    duration_ms: int = 0
    error_code: str | None = None
    approval_required: bool = False


class TimelineStep(BaseModel):
    stage: str
    status: Literal["ok", "warn", "error", "waiting", "cancelled"]
    timestamp_ms: int
    duration_ms: int = 0
    detail: str


class TurnDiagnosis(BaseModel):
    category: str
    summary: str
    remediations: list[str] = []


class PlaygroundTurnView(BaseModel):
    id: str
    session_id: str
    turn_index: int
    agent_id: ResourceId
    agent_revision: RevisionId
    status: TurnStatus
    execution_mode: AgentExecutionMode
    user_message: str
    assistant_message: str | None = None
    structured_output: dict[str, Scalar] | None = None
    tool_calls: list[ToolCallTrace] = []
    timeline: list[TimelineStep] = []
    diagnosis: TurnDiagnosis | None = None
    provider: str | None = None
    model: str | None = None
    routing_mode: str | None = None
    model_request_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    charged_nanos: int | None = None
    cost_usd: str | None = None
    elapsed_ms: int | None = None
    error_code: str | None = None
    parent_turn_id: str | None = None
    created_at: int
    finished_at: int | None = None


class PlaygroundSessionView(BaseModel):
    id: str
    workspace_id: ResourceId
    actor_id: str
    agent_id: ResourceId
    agent_revision: RevisionId
    title: str
    state_session_id: ResourceId
    created_at: int
    updated_at: int
    turn_count: int = 0


class PlaygroundSessionDetail(BaseModel):
    session: PlaygroundSessionView
    agent: AgentRevision
    turns: list[PlaygroundTurnView] = []
    session_state: dict[str, Scalar] = {}
    session_state_revision: int = 0


class PlaygroundStreamEvent(BaseModel):
    type: Literal[
        "status",
        "timeline",
        "tool_call",
        "approval_required",
        "delta",
        "completed",
        "error",
    ]
    turn_id: str
    status: TurnStatus | None = None
    text: str | None = None
    step: TimelineStep | None = None
    tool_call: ToolCallTrace | None = None
    turn: PlaygroundTurnView | None = None
    code: str | None = None
    detail: str | None = None


class PlaygroundReport(BaseModel):
    report_version: Literal[1] = 1
    exported_at: int
    workspace_id: ResourceId
    sha256: RevisionId
    session: PlaygroundSessionView
    agent_id: ResourceId
    agent_revision: RevisionId
    agent_name: str
    execution_modes_used: list[str]
    total_turns: int
    total_input_tokens: int
    total_output_tokens: int
    total_charged_nanos: int | None
    total_cost_usd: str | None
    session_state: dict[str, Scalar]
    turns: list[PlaygroundTurnView]


# Agent Templates contracts


class AgentTemplateInstantiateRequest(StrictInput):
    agent_id: ResourceId | None = None
    execution_mode: AgentExecutionMode = "offline_demo"
    model_route: ResourceId | None = None
    routing_mode: RoutingMode = "free_only"


class AgentTemplateView(BaseModel):
    id: ResourceId
    name: str
    kind: Literal["agent", "team"] = "agent"
    category: str
    description: str
    sample_prompt: str
    default_agent_id: ResourceId
    default_team_id: ResourceId | None = None
    supports_offline_demo: bool = True
    supports_local_model: bool = True
    spec: AgentSpec
    team_members: list[AgentSpec] = []
    team_pattern: str | None = None


class AgentTemplateInstantiateResult(BaseModel):
    template_id: ResourceId
    execution_mode: AgentExecutionMode
    agent: AgentRevision
    team_id: ResourceId | None = None
    team_revision: RevisionId | None = None
    member_agents: list[AgentRevision] = []
