"""Public v1 security, durable approval, workspace artifact, and sandbox contracts."""

from typing import Annotated, Literal

from pydantic import Field

from agentos.models import StrictInput
from agentos.workflows import ResourceId, RevisionId

ApprovalStatus = Literal["pending", "approved", "denied", "expired", "cancelled"]


class ApprovalRequestView(StrictInput):
    id: str
    workspace_id: ResourceId
    run_id: str
    node_id: ResourceId
    action: ResourceId
    requested_by: ResourceId
    status: ApprovalStatus
    created_at: int
    expires_at: int
    decided_by: ResourceId | None = None
    decided_at: int | None = None
    reason: str | None = None


class ApprovalDecision(StrictInput):
    decision: Literal["approve", "deny"]
    reason: Annotated[str, Field(max_length=256)] | None = None


class ArtifactView(StrictInput):
    id: str
    workspace_id: ResourceId
    run_id: str
    node_id: ResourceId
    operation_id: RevisionId
    name: str
    content_type: str
    sha256: RevisionId
    size_bytes: int
    created_at: int
    content: str | None = None


class PolicyDecision(StrictInput):
    allowed: bool
    effect: str
    reason: str


class SandboxStatus(StrictInput):
    backend: str
    available: bool
    reason: str


class SandboxPolicyView(StrictInput):
    max_cpu_seconds: int
    max_memory_mb: int
    timeout_seconds: int
    allow_network: bool
    read_only_rootfs: bool
    allowed_commands: tuple[str, ...]


class SandboxCheckRequest(StrictInput):
    command: Annotated[str, Field(min_length=1, max_length=256)]
    args: Annotated[tuple[str, ...], Field(max_length=16)] = ()
    timeout_seconds: Annotated[int, Field(ge=1, le=30)] = 5
    network: bool = False
