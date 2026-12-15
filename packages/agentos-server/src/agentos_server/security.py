"""Durable approvals, policy engine, and workspace artifact store."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from agentos.security import (
    ApprovalDecision,
    ApprovalRequestView,
    ApprovalStatus,
    ArtifactView,
    PolicyDecision,
)
from agentos.workflows import Approval, WorkflowSpec
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from agentos_server.database import approvals, audit_records, jobs, runs, workspace_artifacts
from agentos_server.guards import redact_secrets
from agentos_server.scheduler import ACTIVE, RunKey, now_ms


class ApprovalError(ValueError):
    def __init__(self, code: str, title: str, status: int = 409) -> None:
        super().__init__(title)
        self.code = code
        self.title = title
        self.status = status


def durable_approval_ancestors(spec: WorkflowSpec, node_id: str) -> set[str]:
    """Return all transitive ancestor IDs of node_id that are durable Approval nodes."""
    by_id = {node.id: node for node in spec.nodes}
    visited: set[str] = set()
    stack = list(by_id[node_id].depends_on)
    found: set[str] = set()
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        node = by_id[current]
        if isinstance(node, Approval) and node.mode == "durable":
            found.add(node.id)
        stack.extend(node.depends_on)
    return found


class PolicyEngine:
    """Explicit effect-class authorization boundary."""

    @staticmethod
    def evaluate(
        effect: str, *, approved: bool = False, sandbox_ready: bool = False
    ) -> PolicyDecision:
        if effect in {"read", "local_marker"}:
            return PolicyDecision(allowed=True, effect=effect, reason="permitted_local_effect")
        if effect == "workspace_artifact":
            if approved:
                return PolicyDecision(
                    allowed=True, effect=effect, reason="durable_approval_verified"
                )
            return PolicyDecision(allowed=False, effect=effect, reason="approval_required")
        if effect == "sandbox_exec":
            if approved and sandbox_ready:
                return PolicyDecision(allowed=True, effect=effect, reason="sandbox_authorized")
            return PolicyDecision(
                allowed=False,
                effect=effect,
                reason="sandbox_unavailable" if not sandbox_ready else "approval_required",
            )
        return PolicyDecision(allowed=False, effect=effect, reason="unknown_effect")


def _approval_view(record: dict[str, object]) -> ApprovalRequestView:
    reason = record.get("reason")
    if isinstance(reason, str):
        record["reason"] = redact_secrets(reason)
    return ApprovalRequestView.model_validate(record)


class ApprovalRepository:
    def __init__(self, db: AsyncConnection, workspace_id: str) -> None:
        self._db = db
        self._workspace = workspace_id

    async def list(self, status: ApprovalStatus | None = None) -> list[ApprovalRequestView]:
        stmt = select(approvals).where(approvals.c.workspace_id == self._workspace)
        if status is not None:
            stmt = stmt.where(approvals.c.status == status)
        stmt = stmt.order_by(approvals.c.created_at.desc(), approvals.c.id)
        rows = (await self._db.execute(stmt)).mappings()
        return [_approval_view(dict(row)) for row in rows]

    async def get(self, approval_id: str) -> ApprovalRequestView | None:
        row = (
            (
                await self._db.execute(
                    select(approvals).where(
                        approvals.c.workspace_id == self._workspace,
                        approvals.c.id == approval_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return _approval_view(dict(row)) if row is not None else None

    async def has_approved_ancestor(self, run_id: str, node_ids: set[str]) -> bool:
        if not node_ids:
            return False
        matched = await self._db.scalar(
            select(approvals.c.id).where(
                approvals.c.workspace_id == self._workspace,
                approvals.c.run_id == run_id,
                approvals.c.node_id.in_(node_ids),
                approvals.c.status == "approved",
            )
        )
        return matched is not None

    async def decide(
        self,
        approval_id: str,
        actor_id: str,
        decision: ApprovalDecision,
    ) -> ApprovalRequestView:
        row = (
            (
                await self._db.execute(
                    select(approvals).where(
                        approvals.c.workspace_id == self._workspace,
                        approvals.c.id == approval_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise ApprovalError("not_found", "Approval request not found", 404)

        key = RunKey(self._workspace, str(row["run_id"]))
        active_run = await self._db.scalar(
            select(runs.c.status).where(key.run, runs.c.status.in_(ACTIVE)).with_for_update()
        )
        if active_run is None:
            raise ApprovalError("run_terminal", "Run is no longer active", 409)

        # Re-read approval under the run lock.
        locked = (
            (
                await self._db.execute(
                    select(approvals).where(
                        approvals.c.workspace_id == self._workspace,
                        approvals.c.id == approval_id,
                    )
                )
            )
            .mappings()
            .one()
        )
        now = await now_ms(self._db)
        if locked["status"] != "pending":
            raise ApprovalError("approval_settled", "Approval request already decided", 409)
        if int(locked["expires_at"]) <= now:
            await self._db.execute(
                approvals.update()
                .where(approvals.c.workspace_id == self._workspace, approvals.c.id == approval_id)
                .values(status="expired", decided_at=now, reason="approval_expired")
            )
            await self._db.execute(
                jobs.update()
                .where(
                    key.steps,
                    jobs.c.node_id == locked["node_id"],
                    jobs.c.status == "waiting_approval",
                )
                .values(status="ready", available_at=now)
            )
            await self._db.execute(runs.update().where(key.run).values(status="running"))
            await key.event(self._db, "approval.expired", str(locked["node_id"]))
            raise ApprovalError("approval_expired", "Approval request expired", 409)

        new_status: ApprovalStatus = "approved" if decision.decision == "approve" else "denied"
        safe_reason = redact_secrets(decision.reason)[:256] if decision.reason is not None else None
        await self._db.execute(
            approvals.update()
            .where(approvals.c.workspace_id == self._workspace, approvals.c.id == approval_id)
            .values(
                status=new_status,
                decided_by=actor_id,
                decided_at=now,
                reason=safe_reason,
            )
        )
        await self._db.execute(
            audit_records.insert().values(
                workspace_id=self._workspace,
                id=uuid4().hex,
                actor_id=actor_id,
                action=f"approval.{new_status}",
                resource_id=approval_id,
                revision=str(locked["run_id"]),
                timestamp=datetime.now(UTC).isoformat(timespec="milliseconds"),
            )
        )
        await self._db.execute(
            jobs.update()
            .where(
                key.steps,
                jobs.c.node_id == locked["node_id"],
                jobs.c.status == "waiting_approval",
            )
            .values(status="ready", available_at=now)
        )
        await self._db.execute(runs.update().where(key.run).values(status="running"))
        event_kind: Literal["approval.approved", "approval.denied"] = (
            "approval.approved" if new_status == "approved" else "approval.denied"
        )
        await key.event(self._db, event_kind, str(locked["node_id"]))

        updated = await self.get(approval_id)
        assert updated is not None
        return updated


class ArtifactRepository:
    def __init__(self, db: AsyncConnection, workspace_id: str) -> None:
        self._db = db
        self._workspace = workspace_id

    async def list(self, run_id: str | None = None) -> list[ArtifactView]:
        stmt = select(workspace_artifacts).where(
            workspace_artifacts.c.workspace_id == self._workspace
        )
        if run_id is not None:
            stmt = stmt.where(workspace_artifacts.c.run_id == run_id)
        stmt = stmt.order_by(workspace_artifacts.c.created_at.desc(), workspace_artifacts.c.id)
        rows = (await self._db.execute(stmt)).mappings()
        return [ArtifactView.model_validate(dict(row) | {"content": None}) for row in rows]

    async def get(self, artifact_id: str) -> ArtifactView | None:
        row = (
            (
                await self._db.execute(
                    select(workspace_artifacts).where(
                        workspace_artifacts.c.workspace_id == self._workspace,
                        workspace_artifacts.c.id == artifact_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return ArtifactView.model_validate(dict(row)) if row is not None else None

    async def publish(
        self,
        run_id: str,
        node_id: str,
        operation_id: str,
        name: str,
        content: str,
        now: int,
        *,
        content_type: str = "application/json",
    ) -> ArtifactView:
        existing = (
            (
                await self._db.execute(
                    select(workspace_artifacts).where(
                        and_(
                            workspace_artifacts.c.workspace_id == self._workspace,
                            workspace_artifacts.c.operation_id == operation_id,
                        )
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        if existing is not None:
            return ArtifactView.model_validate(dict(existing))
        raw_bytes = content.encode("utf-8")
        digest_hex = hashlib.sha256(raw_bytes).hexdigest()
        artifact_id = uuid4().hex
        await self._db.execute(
            workspace_artifacts.insert().values(
                workspace_id=self._workspace,
                id=artifact_id,
                run_id=run_id,
                node_id=node_id,
                operation_id=operation_id,
                name=name,
                content_type=content_type,
                sha256=digest_hex,
                size_bytes=len(raw_bytes),
                content=content,
                created_at=now,
            )
        )
        created = await self.get(artifact_id)
        assert created is not None
        return created
