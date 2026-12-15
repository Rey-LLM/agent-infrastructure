"""Fail-closed sandbox execution boundary and policy enforcement."""

from __future__ import annotations

import os
import sys
from typing import Annotated, Protocol

from agentos.models import StrictInput
from agentos.security import SandboxStatus
from pydantic import Field


class SandboxUnavailableError(RuntimeError):
    code = "sandbox_unavailable"


class SandboxPolicyError(ValueError):
    code = "sandbox_policy_denied"


class SandboxPolicy(StrictInput):
    max_cpu_seconds: Annotated[int, Field(ge=1, le=30)] = 5
    max_memory_mb: Annotated[int, Field(ge=32, le=512)] = 128
    timeout_seconds: Annotated[int, Field(ge=1, le=30)] = 10
    allow_network: bool = False
    read_only_rootfs: bool = True
    allowed_commands: Annotated[tuple[str, ...], Field(min_length=1, max_length=16)] = (
        "/usr/bin/python3",
    )


class SandboxRequest(StrictInput):
    command: Annotated[str, Field(min_length=1, max_length=256)]
    args: Annotated[tuple[str, ...], Field(max_length=16)] = ()
    stdin: Annotated[str, Field(max_length=8192)] = ""
    timeout_seconds: Annotated[int, Field(ge=1, le=30)] = 5
    network: bool = False


class SandboxResult(StrictInput):
    exit_code: int
    stdout: Annotated[str, Field(max_length=16384)]
    stderr: Annotated[str, Field(max_length=4096)]
    timed_out: bool = False


class SandboxBackend(Protocol):
    def status(self) -> SandboxStatus: ...

    async def run(self, request: SandboxRequest, policy: SandboxPolicy) -> SandboxResult: ...


class UnprovisionedLinuxSandbox:
    """Default backend that always fails closed unless verified Linux isolation is provisioned."""

    def status(self) -> SandboxStatus:
        backend = os.environ.get("AGENTOS_SANDBOX_BACKEND", "none")
        if sys.platform != "linux":
            return SandboxStatus(
                backend=backend,
                available=False,
                reason="Isolated execution requires a provisioned Linux sandbox host",
            )
        if backend not in {"bubblewrap", "container"}:
            return SandboxStatus(
                backend=backend,
                available=False,
                reason="No verified Linux isolation backend is configured",
            )
        return SandboxStatus(
            backend=backend,
            available=False,
            reason="Sandbox verification gate must be enabled explicitly by the host operator",
        )

    async def run(self, request: SandboxRequest, policy: SandboxPolicy) -> SandboxResult:
        raise SandboxUnavailableError(self.status().reason)


class PolicyEnforcedSandbox:
    """Enforce resource, network, and command allowlist bounds before invoking any backend."""

    def __init__(
        self,
        policy: SandboxPolicy | None = None,
        backend: SandboxBackend | None = None,
    ) -> None:
        self.policy = policy or SandboxPolicy()
        self.backend: SandboxBackend = backend or UnprovisionedLinuxSandbox()

    def status(self) -> SandboxStatus:
        return self.backend.status()

    async def execute(self, request: SandboxRequest) -> SandboxResult:
        if request.network and not self.policy.allow_network:
            raise SandboxPolicyError("Network egress is disabled in sandbox policy")
        if request.timeout_seconds > self.policy.timeout_seconds:
            raise SandboxPolicyError("Requested timeout exceeds sandbox policy limit")
        if request.command not in self.policy.allowed_commands:
            raise SandboxPolicyError("Command is not on the sandbox allowlist")
        state = self.backend.status()
        if not state.available:
            raise SandboxUnavailableError(state.reason)
        return await self.backend.run(request, self.policy)
