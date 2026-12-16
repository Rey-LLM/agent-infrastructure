"""Fail-closed sandbox execution boundary, argument sanitization, and Linux bwrap builder."""

from __future__ import annotations

import os
import sys
from typing import Annotated, Protocol

from agentos.models import StrictInput
from agentos.security import PolicyDecision, SandboxPolicyView, SandboxStatus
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

    def to_view(self) -> SandboxPolicyView:
        return SandboxPolicyView(
            max_cpu_seconds=self.max_cpu_seconds,
            max_memory_mb=self.max_memory_mb,
            timeout_seconds=self.timeout_seconds,
            allow_network=self.allow_network,
            read_only_rootfs=self.read_only_rootfs,
            allowed_commands=self.allowed_commands,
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


def build_linux_bwrap_argv(request: SandboxRequest, policy: SandboxPolicy) -> list[str]:
    """Build a hardened Linux bubblewrap command line with network/filesystem isolation."""
    PolicyEnforcedSandbox(policy).validate(request)
    if request.network or not policy.read_only_rootfs:
        raise SandboxPolicyError("Linux isolation requires a read-only root and no network")
    argv = [
        "/usr/bin/bwrap",
        "--die-with-parent",
        "--new-session",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup",
        "--unshare-net",
        "--disable-userns",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/usr/bin",
        "/usr/bin",
        "--ro-bind",
        "/usr/lib",
        "/usr/lib",
        "--ro-bind-try",
        "/lib",
        "/lib",
        "--ro-bind-try",
        "/lib64",
        "/lib64",
        "--size",
        str(min(16, policy.max_memory_mb // 4) * 1024 * 1024),
        "--tmpfs",
        "/tmp",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--remount-ro",
        "/",
        "--chdir",
        "/tmp",
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/bin",
        "--setenv",
        "HOME",
        "/tmp",
        "--",
        request.command,
        *request.args,
    ]
    return argv


class UnprovisionedLinuxSandbox:
    """Default backend that always fails closed unless verified Linux isolation is provisioned."""

    def status(self) -> SandboxStatus:
        backend = os.environ.get("AGENTOS_SANDBOX_BACKEND", "none")
        if backend not in {"bubblewrap", "container", "none"}:
            backend = "unknown"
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
        reason = "Execution disabled. No verified resource and process isolation backend ships yet."
        if backend == "bubblewrap" and not os.access("/usr/bin/bwrap", os.X_OK):
            reason = "Execution disabled. The Linux bubblewrap prerequisite is missing."
        return SandboxStatus(backend=backend, available=False, reason=reason)

    async def run(self, request: SandboxRequest, policy: SandboxPolicy) -> SandboxResult:
        raise SandboxUnavailableError(self.status().reason)


class PolicyEnforcedSandbox:
    """Enforce resource, network, argument safety, and allowlist bounds before invoking backend."""

    def __init__(
        self,
        policy: SandboxPolicy | None = None,
        backend: SandboxBackend | None = None,
    ) -> None:
        self.policy = policy or SandboxPolicy()
        self.backend: SandboxBackend = backend or UnprovisionedLinuxSandbox()

    def status(self) -> SandboxStatus:
        return self.backend.status()

    def validate(self, request: SandboxRequest) -> None:
        if "\x00" in request.command or any("\x00" in arg for arg in request.args):
            raise SandboxPolicyError("Null bytes are forbidden in sandbox commands and arguments")
        if ".." in request.command.replace("\\", "/").split("/"):
            raise SandboxPolicyError("Path traversal is forbidden in sandbox commands")
        if any(".." in arg.replace("\\", "/").split("/") for arg in request.args):
            raise SandboxPolicyError("Path traversal is forbidden in sandbox arguments")
        if request.network and not self.policy.allow_network:
            raise SandboxPolicyError("Network egress is disabled in sandbox policy")
        if request.timeout_seconds > self.policy.timeout_seconds:
            raise SandboxPolicyError("Requested timeout exceeds sandbox policy limit")
        if request.command not in self.policy.allowed_commands:
            raise SandboxPolicyError("Command is not on the sandbox allowlist")

    def check(self, request: SandboxRequest) -> PolicyDecision:
        try:
            self.validate(request)
        except SandboxPolicyError as exc:
            return PolicyDecision(allowed=False, effect="sandbox_exec", reason=str(exc))
        state = self.backend.status()
        if not state.available:
            return PolicyDecision(allowed=False, effect="sandbox_exec", reason=state.reason)
        return PolicyDecision(
            allowed=True, effect="sandbox_exec", reason="sandbox_policy_and_backend_ready"
        )

    async def execute(self, request: SandboxRequest) -> SandboxResult:
        self.validate(request)
        state = self.backend.status()
        if not state.available:
            raise SandboxUnavailableError(state.reason)
        return await self.backend.run(request, self.policy)
