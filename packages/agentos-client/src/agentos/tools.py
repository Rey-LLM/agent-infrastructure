"""Public metadata for the narrow, fixture-only tool profile."""

from typing import Annotated, Literal

from pydantic import Field

from agentos.models import StrictInput
from agentos.workflows import McpToolName, PluginName, ResourceId, RevisionId


class ToolInput(StrictInput):
    """Fixture calls have an empty arguments object."""


class ToolOutput(StrictInput):
    notes: Annotated[str, Field(min_length=1, max_length=4096)]


class PluginManifest(StrictInput):
    name: PluginName
    api_version: Literal[1]
    distribution: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
    version: Annotated[str, Field(pattern=r"^[0-9][a-zA-Z0-9.+-]{0,63}$")]
    entry_point: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}:[a-z][a-z0-9_]{0,63}$")]
    source_sha256: RevisionId


class McpToolManifest(StrictInput):
    name: McpToolName
    server: ResourceId
    transport: Literal["stdio", "streamable_http"]
    remote_tool: Annotated[str, Field(pattern=r"^[a-zA-Z0-9._:-]{1,64}$")]
    schema_sha256: RevisionId


class McpServerSummary(StrictInput):
    name: ResourceId
    transport: Literal["stdio", "streamable_http"]
    enabled: bool
    tools: list[McpToolManifest]


class ToolManifest(StrictInput):
    name: ResourceId
    version: int
    effect: Literal["read", "local_marker", "workspace_artifact"]
    digest: RevisionId
    enabled: bool
    plugin: PluginManifest | None = None
    mcp: McpToolManifest | None = None


class ToolOperation(StrictInput):
    node_id: ResourceId
    fence: int
    operation_id: RevisionId
    tool: ResourceId
    manifest_digest: RevisionId
    state: Literal["held", "dispatched", "succeeded", "rejected", "failed", "cancelled", "unknown"]
    held_at: int
    dispatched_at: int | None
    finished_at: int | None
    output_digest: RevisionId | None
    reason: str | None
