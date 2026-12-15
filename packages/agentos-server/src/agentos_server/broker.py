"""Narrow native tool profile. The SQL run lock serializes every broker transition."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Literal

from agentos.tools import (
    McpServerSummary,
    McpToolManifest,
    PluginManifest,
    ToolInput,
    ToolManifest,
    ToolOperation,
    ToolOutput,
)
from agentos.workflows import FixtureAgent
from pydantic import ValidationError
from sqlalchemy import and_, case, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.sql.elements import ColumnElement

from agentos_server.database import attempts, fixture_markers, runs
from agentos_server.database import tool_operations as ops
from agentos_server.fixture import RELEASE_NOTES, StepFailure
from agentos_server.guards import detect_secrets
from agentos_server.workflow import compile_workflow

if TYPE_CHECKING:
    from agentos_server.scheduler import Claim, RunKey


def digest(data: object) -> str:
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


class ToolSchemaDriftError(Exception):
    """Raised when a remote MCP tool schema changes between approval and dispatch."""


def manifest(
    name: str,
    effect: Literal["read", "local_marker", "workspace_artifact"],
    plugin: PluginManifest | None = None,
    mcp: McpToolManifest | None = None,
) -> ToolManifest:
    contract: dict[str, object] = {
        "name": name,
        "effect": effect,
        "version": 1,
        "input": ToolInput.model_json_schema(),
        "output": ToolOutput.model_json_schema(),
    }
    if plugin:
        contract["plugin"] = plugin.model_dump(mode="json")
    if mcp:
        contract["mcp"] = mcp.model_dump(mode="json")
    return ToolManifest(
        name=name,
        effect=effect,
        version=1,
        digest=digest(contract),
        enabled=True,
        plugin=plugin,
        mcp=mcp,
    )


NATIVE = {
    "read_notes": manifest("read_notes", "read"),
    "mark_review": manifest("mark_review", "local_marker"),
}
PUBLISH_REPORT = manifest("publish_report", "workspace_artifact")
BUILTINS = NATIVE | {"publish_report": PUBLISH_REPORT}
Handler = Callable[[ToolInput, str], Awaitable[ToolOutput]]


async def read_bundled_notes(arguments: ToolInput, operation_id: str) -> ToolOutput:
    return ToolOutput(notes=RELEASE_NOTES)


class ToolRegistry:
    """Code-owned registrations. No discovery or runtime import from workflow data."""

    def __init__(self, enabled: bool = True, *, enable_artifacts: bool = False) -> None:
        self.handlers: dict[str, Handler] = dict.fromkeys(NATIVE, read_bundled_notes)
        self.enabled = enabled
        self.manifests = NATIVE.copy()
        self._mcp_servers: dict[str, McpServerSummary] = {}
        if enable_artifacts:
            self.enable_artifacts()

    def enable_artifacts(self) -> None:
        self.manifests["publish_report"] = PUBLISH_REPORT
        self.handlers["publish_report"] = read_bundled_notes

    def register_mcp_server(self, summary: McpServerSummary) -> None:
        self._mcp_servers[summary.name] = summary

    def mcp_servers(self) -> list[McpServerSummary]:
        return [
            item.model_copy(
                update={
                    "enabled": self.enabled and any(t.name in self.handlers for t in item.tools)
                }
            )
            for item in self._mcp_servers.values()
        ]

    def register(self, plugin: PluginManifest, handler: Handler) -> None:
        if plugin.name in self.manifests:
            raise ValueError("Duplicate tool")
        self.manifests[plugin.name] = manifest(plugin.name, "read", plugin=plugin)
        self.handlers[plugin.name] = handler

    def register_mcp(self, mcp: McpToolManifest, handler: Handler) -> None:
        if mcp.name in self.manifests:
            raise ValueError("Duplicate tool")
        self.manifests[mcp.name] = manifest(mcp.name, "read", mcp=mcp)
        self.handlers[mcp.name] = handler

    def revoke(self, name: str) -> None:
        self.handlers.pop(name, None)

    def catalog(self) -> list[ToolManifest]:
        return [
            item.model_copy(update={"enabled": self.enabled and name in self.handlers})
            for name, item in self.manifests.items()
        ]

    def resolve(self, name: str, pin: str) -> Handler | None:
        if not self.enabled or name not in self.manifests or self.manifests[name].digest != pin:
            return None
        return self.handlers.get(name)


def scope(key: RunKey) -> ColumnElement[bool]:
    return and_(ops.c.workspace_id == key.workspace, ops.c.run_id == key.run_id)


def current(lease: Claim) -> ColumnElement[bool]:
    return and_(scope(lease.key), ops.c.node_id == lease.node.id, ops.c.fence == lease.fence)


async def inspect_tools(db: AsyncConnection, key: RunKey) -> list[ToolOperation]:
    rows = await db.execute(
        select(*(ops.c[name] for name in ToolOperation.model_fields))
        .where(scope(key))
        .order_by(ops.c.held_at, ops.c.node_id, ops.c.fence)
    )
    return [ToolOperation.model_validate(dict(row)) for row in rows.mappings()]


async def hold(db: AsyncConnection, lease: Claim, now: int) -> None:
    if not isinstance(lease.node, FixtureAgent) or not lease.node.tools:
        return
    name = lease.node.tools[0]
    # Reuse the original pin and logical ID across attempts. The fence identifies the receipt.
    previous = await db.scalar(
        select(ops.c.manifest_digest)
        .where(scope(lease.key), ops.c.node_id == lease.node.id)
        .order_by(ops.c.fence)
        .limit(1)
    )
    pin = previous or lease.node.tool_revision or BUILTINS[name].digest
    identifier = digest([lease.key.workspace, lease.key.run_id, lease.node.id, name, pin, {}])
    await db.execute(
        ops.insert().values(
            workspace_id=lease.key.workspace,
            run_id=lease.key.run_id,
            node_id=lease.node.id,
            fence=lease.fence,
            operation_id=identifier,
            tool=name,
            manifest_digest=pin,
            state="held",
            held_at=now,
        )
    )


async def interrupt(
    db: AsyncConnection, condition: ColumnElement[bool], now: int, reason: str
) -> None:
    await db.execute(
        ops.update()
        .where(condition, ops.c.state.in_(("held", "dispatched")))
        .values(
            state=case((ops.c.state == "held", "cancelled"), else_="unknown"),
            reason=reason,
            finished_at=now,
        )
    )


async def reserved(db: AsyncConnection, lease: Claim) -> bool:
    if not isinstance(lease.node, FixtureAgent):
        return True
    return bool(
        await db.scalar(
            select(attempts.c.model_calls).where(
                lease.key.history,
                attempts.c.node_id == lease.node.id,
                attempts.c.fence == lease.fence,
                attempts.c.owner == lease.owner,
                attempts.c.status == "claimed",
                attempts.c.tool_calls == len(lease.node.tools),
            )
        )
    )


async def ready(db: AsyncConnection, lease: Claim) -> bool:
    if not await reserved(db, lease):
        return False
    if not isinstance(lease.node, FixtureAgent) or not lease.node.tools:
        return True
    return bool(
        await db.scalar(
            select(ops.c.output_digest).where(
                current(lease), ops.c.state == "succeeded", ops.c.tool == lease.node.tools[0]
            )
        )
    )


class ToolBroker:
    def __init__(self, engine: AsyncEngine, registry: ToolRegistry) -> None:
        self.engine = engine
        self.registry = registry

    async def invoke(self, lease: Claim) -> ToolOutput:
        async with self.engine.begin() as db:
            now = await lease.lock(db)
            if now is None or not await reserved(db, lease):
                raise StepFailure("tool_denied")
            row = (
                await db.execute(select(ops).where(current(lease), ops.c.state == "held"))
            ).first()
            if row is None:
                raise StepFailure("tool_unavailable")
            original = await db.scalar(
                select(runs.c.revision).where(lease.key.run, runs.c.actor_id == lease.actor_id)
            )
            handler = self.registry.resolve(row.tool, row.manifest_digest)
            if (
                original != compile_workflow(lease.spec).revision
                or lease.node not in lease.spec.nodes
                or not isinstance(lease.node, FixtureAgent)
                or lease.node.tools != (row.tool,)
            ):
                raise StepFailure("tool_denied")
            if (
                handler is not None
                and self.registry.manifests[row.tool].effect == "workspace_artifact"
            ):
                from agentos_server.security import (
                    ApprovalRepository,
                    PolicyEngine,
                    durable_approval_ancestors,
                )

                ancestors = durable_approval_ancestors(lease.spec, lease.node.id)
                approved = await ApprovalRepository(db, lease.key.workspace).has_approved_ancestor(
                    lease.key.run_id, ancestors
                )
                if not PolicyEngine.evaluate("workspace_artifact", approved=approved).allowed:
                    handler = None
            if handler is None:
                await db.execute(
                    ops.update()
                    .where(current(lease))
                    .values(state="rejected", finished_at=now, reason="tool_denied")
                )
            else:
                await db.execute(
                    ops.update().where(current(lease)).values(state="dispatched", dispatched_at=now)
                )
        if handler is None:
            raise StepFailure("tool_denied")

        result: ToolOutput | None = None
        failure = "invalid_tool_output"
        timeout_seconds = 5 if self.registry.manifests[row.tool].mcp is not None else 2
        try:
            async with asyncio.timeout(timeout_seconds):
                response = await handler(ToolInput(), row.operation_id)
                result = ToolOutput.model_validate(response.model_dump())
        except ToolSchemaDriftError:
            failure = "tool_denied"
        except (TimeoutError, OSError):
            failure = "tool_disconnected"
        except (ValidationError, AttributeError, TypeError, ValueError):
            pass
        except Exception:
            # In-process extension failures must not disclose exception text or kill the worker.
            failure = "tool_error"

        async with self.engine.begin() as db:
            now = await lease.lock(db)
            if now is None:
                raise StepFailure("tool_denied")
            active = and_(current(lease), ops.c.state == "dispatched")
            dispatched_at = await db.scalar(select(ops.c.dispatched_at).where(active))
            if self.registry.resolve(row.tool, row.manifest_digest) is not handler:
                failure, result = "tool_denied", None
            if result is None:
                await db.execute(
                    ops.update()
                    .where(active)
                    .values(state="failed", finished_at=now, reason=failure)
                )
                from agentos_server.observability import TraceRepository

                await TraceRepository(db, lease.key.workspace).record_span(
                    trace_id=lease.key.run_id,
                    run_id=lease.key.run_id,
                    node_id=lease.node.id,
                    name=f"tool:{row.tool}",
                    kind="tool",
                    status="error",
                    started_at=int(dispatched_at) if dispatched_at is not None else now,
                    ended_at=now,
                    attributes={"tool": row.tool, "fence": lease.fence, "reason": failure},
                )
            else:
                receipt = await db.scalar(
                    ops.update()
                    .where(active)
                    .values(
                        state="succeeded",
                        finished_at=now,
                        output_digest=digest(result.model_dump()),
                    )
                    .returning(ops.c.operation_id)
                )
                if not receipt:
                    raise StepFailure("tool_unavailable")
                from agentos_server.observability import TraceRepository

                await TraceRepository(db, lease.key.workspace).record_span(
                    trace_id=lease.key.run_id,
                    run_id=lease.key.run_id,
                    node_id=lease.node.id,
                    name=f"tool:{row.tool}",
                    kind="tool",
                    status="ok",
                    started_at=int(dispatched_at) if dispatched_at is not None else now,
                    ended_at=now,
                    attributes={
                        "tool": row.tool,
                        "fence": lease.fence,
                        "effect": self.registry.manifests[row.tool].effect,
                    },
                )
                if self.registry.manifests[row.tool].effect == "local_marker":
                    await self._mark(db, lease, receipt, now)
                elif self.registry.manifests[row.tool].effect == "workspace_artifact":
                    from agentos_server.security import (
                        ApprovalRepository,
                        ArtifactRepository,
                        PolicyEngine,
                        durable_approval_ancestors,
                    )

                    ancestors = durable_approval_ancestors(lease.spec, lease.node.id)
                    approved = await ApprovalRepository(
                        db, lease.key.workspace
                    ).has_approved_ancestor(lease.key.run_id, ancestors)
                    if not PolicyEngine.evaluate("workspace_artifact", approved=approved).allowed:
                        raise StepFailure("tool_denied")
                    findings = [
                        item.model_dump(mode="json")
                        for parent in lease.inputs
                        for item in parent.findings
                    ]
                    failures = {k: v for parent in lease.inputs for k, v in parent.failures.items()}
                    report = json.dumps(
                        {
                            "run_id": lease.key.run_id,
                            "node_id": lease.node.id,
                            "findings": findings,
                            "failures": failures,
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    if detect_secrets(report):
                        raise StepFailure("secret_detected")
                    await ArtifactRepository(db, lease.key.workspace).publish(
                        lease.key.run_id,
                        lease.node.id,
                        receipt,
                        f"report-{lease.key.run_id[:8]}.json",
                        report,
                        now,
                    )
                return result
        raise StepFailure(failure, retryable=failure == "tool_disconnected")

    @staticmethod
    async def _mark(db: AsyncConnection, lease: Claim, identifier: str, now: int) -> None:
        existing = await db.scalar(
            select(fixture_markers.c.operation_id).where(
                fixture_markers.c.workspace_id == lease.key.workspace,
                fixture_markers.c.operation_id == identifier,
            )
        )
        if existing is None:
            await db.execute(
                fixture_markers.insert().values(
                    workspace_id=lease.key.workspace,
                    operation_id=identifier,
                    run_id=lease.key.run_id,
                    node_id=lease.node.id,
                    recorded_at=now,
                )
            )
