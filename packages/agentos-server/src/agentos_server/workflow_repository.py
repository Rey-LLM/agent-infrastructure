"""Store workflow definitions as immutable, scoped SQL records."""

from datetime import UTC, datetime

from agentos.workflows import WorkflowRevision, WorkflowSpec, WorkflowSummary
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from agentos_server.database import audit_records, workflow_revisions
from agentos_server.workflow import WorkflowPlan


class WorkflowRepository:
    def __init__(self, connection: AsyncConnection, workspace_id: str) -> None:
        self._connection = connection
        self._workspace_id = workspace_id

    async def publish(
        self, workflow_id: str, plan: WorkflowPlan, *, actor_id: str, request_id: str
    ) -> bool:
        insert = sqlite_insert if self._connection.dialect.name == "sqlite" else postgres_insert
        statement = (
            insert(workflow_revisions)
            .values(
                workspace_id=self._workspace_id,
                workflow_id=workflow_id,
                revision=plan.revision,
                canonical_spec=plan.canonical_spec,
            )
            .on_conflict_do_nothing(index_elements=["workspace_id", "workflow_id", "revision"])
            .returning(workflow_revisions.c.revision)
        )
        if (await self._connection.execute(statement)).scalar_one_or_none() is None:
            return False
        await self._connection.execute(
            audit_records.insert().values(
                workspace_id=self._workspace_id,
                id=request_id,
                actor_id=actor_id,
                action="workflow.published",
                resource_id=workflow_id,
                revision=plan.revision,
                timestamp=datetime.now(UTC).isoformat(timespec="milliseconds"),
            )
        )
        return True

    async def get(self, workflow_id: str, revision: str) -> WorkflowRevision | None:
        statement = select(workflow_revisions.c.canonical_spec).where(
            workflow_revisions.c.workspace_id == self._workspace_id,
            workflow_revisions.c.workflow_id == workflow_id,
            workflow_revisions.c.revision == revision,
        )
        canonical = (await self._connection.execute(statement)).scalar_one_or_none()
        if canonical is None:
            return None
        return WorkflowRevision(
            workflow_id=workflow_id,
            revision=revision,
            spec=WorkflowSpec.model_validate_json(canonical),
        )

    async def list_revisions(self, limit: int = 100) -> list[WorkflowSummary]:
        rows = (
            await self._connection.execute(
                select(
                    workflow_revisions.c.workflow_id,
                    workflow_revisions.c.revision,
                    workflow_revisions.c.canonical_spec,
                )
                .where(workflow_revisions.c.workspace_id == self._workspace_id)
                .order_by(workflow_revisions.c.workflow_id, workflow_revisions.c.revision)
                .limit(max(1, min(limit, 200)))
            )
        ).all()
        summaries: list[WorkflowSummary] = []
        for wf_id, rev, raw in rows:
            spec = WorkflowSpec.model_validate_json(raw)
            summaries.append(
                WorkflowSummary(
                    workflow_id=str(wf_id),
                    revision=str(rev),
                    node_count=len(spec.nodes),
                    output=spec.output,
                    max_model_calls=spec.max_model_calls,
                    max_tool_calls=spec.max_tool_calls,
                )
            )
        return summaries
