"""AgentOS v1 workflow authoring contracts."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

ResourceId = Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,64}$")]
RevisionId = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Term = Annotated[str, Field(min_length=1, max_length=80, pattern=r"\S")]


class FixtureAgent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["fixture_agent"]
    id: ResourceId
    required_terms: Annotated[tuple[Term, ...], Field(min_length=1, max_length=8)]


class Join(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["join"]
    id: ResourceId
    depends_on: Annotated[tuple[ResourceId, ...], Field(min_length=2, max_length=8)]


Node = Annotated[FixtureAgent | Join, Field(discriminator="kind")]


class WorkflowSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Annotated[int, Field(ge=1, le=1)]
    nodes: Annotated[tuple[Node, ...], Field(min_length=1, max_length=16)]
    output: ResourceId
    max_model_calls: Annotated[int, Field(ge=1, le=8)]


class WorkflowRevision(BaseModel):
    workflow_id: ResourceId
    revision: RevisionId
    spec: WorkflowSpec
