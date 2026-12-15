"""Public metadata for the narrow, fixture-only tool profile."""

from typing import Annotated, Literal

from pydantic import Field

from agentos.models import StrictInput
from agentos.workflows import ResourceId, RevisionId


class ToolInput(StrictInput):
    """Fixture calls have an empty arguments object."""


class ToolOutput(StrictInput):
    notes: Annotated[str, Field(min_length=1, max_length=4096)]


class ToolManifest(StrictInput):
    name: ResourceId
    version: int
    effect: Literal["read", "local_marker"]
    digest: RevisionId
    enabled: bool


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
