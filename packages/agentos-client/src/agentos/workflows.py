"""AgentOS v1 workflow authoring contracts."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

ResourceId = Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,64}$")]
RevisionId = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
PluginName = Annotated[str, Field(pattern=r"^plugin_[a-z0-9_]{1,57}$")]
McpToolName = Annotated[str, Field(pattern=r"^mcp_[a-z0-9_]{1,59}$")]
Term = Annotated[str, Field(min_length=1, max_length=80, pattern=r"\S")]
RoutingMode = Literal["configured", "free_only", "local_only", "budget_controlled", "quality_first"]


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    id: ResourceId
    depends_on: Annotated[tuple[ResourceId, ...], Field(max_length=8)] = ()
    when: Literal["always", "all_present", "any_missing"] = "always"


class FixtureAgent(Step):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["fixture_agent"]
    tools: Annotated[
        tuple[
            Literal["read_notes", "mark_review", "publish_report"] | PluginName | McpToolName, ...
        ],
        Field(max_length=1),
    ] = ()
    tool_revision: RevisionId | None = None
    memory_query: Annotated[str, Field(min_length=1, max_length=256, pattern=r"\w")] | None = None
    required_terms: Annotated[tuple[Term, ...], Field(min_length=1, max_length=8)]
    model_route: ResourceId | None = None
    routing_mode: RoutingMode | None = None


class Join(Step):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["join"]
    policy: Literal["fail_fast", "collect"] = "fail_fast"


class Transform(Step):
    kind: Literal["transform"]
    select: Literal["missing", "present"]


class FanOut(Step):
    kind: Literal["fan_out"]
    max_items: Annotated[int, Field(ge=1, le=64)]


class Approval(Step):
    kind: Literal["approval"]
    mode: Literal["closed", "durable"] = "closed"
    action: ResourceId | None = None
    ttl_seconds: Annotated[int, Field(ge=1, le=86400)] = 3600


Node = Annotated[FixtureAgent | Join | Transform | FanOut | Approval, Field(discriminator="kind")]


class WorkflowSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Annotated[int, Field(ge=1, le=1)]
    nodes: Annotated[tuple[Node, ...], Field(min_length=1, max_length=16)]
    output: ResourceId
    max_tool_calls: Annotated[int, Field(ge=0, le=8)] = 0
    timeout_seconds: Annotated[int, Field(ge=1, le=3600)] = 300
    max_attempts: Annotated[int, Field(ge=1, le=5)] = 3
    max_model_calls: Annotated[int, Field(ge=1, le=8)]


class WorkflowRevision(BaseModel):
    workflow_id: ResourceId
    revision: RevisionId
    spec: WorkflowSpec


class WorkflowSummary(BaseModel):
    workflow_id: ResourceId
    revision: RevisionId
    node_count: int
    output: ResourceId
    max_model_calls: int
    max_tool_calls: int


class WorkflowTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: ResourceId
    name: str
    category: Literal[
        "offline_review", "approvals", "memory", "branching", "multi_agent", "model_gateway"
    ]
    description: str
    requires_gateway: bool = False
    requires_artifacts: bool = False
    default_workflow_id: ResourceId
    spec: WorkflowSpec


class PortableWorkflowBundle(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    bundle_version: Literal[1] = 1
    workflow_id: ResourceId
    revision: RevisionId
    sha256: RevisionId
    required_tools: tuple[str, ...] = ()
    required_model_routes: tuple[ResourceId, ...] = ()
    requires_approval: bool = False
    spec: WorkflowSpec
