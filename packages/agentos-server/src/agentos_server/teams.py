"""Multi-Agent Teams repository, acyclic delegation verifier, and bounded TeamOrchestrator."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from graphlib import CycleError, TopologicalSorter
from typing import Any, Literal, cast
from uuid import uuid4

from agentos.agents import AgentRevision
from agentos.models import Scalar
from agentos.teams import (
    TeamApprovalDecision,
    TeamHandoffRecord,
    TeamMemberSpec,
    TeamRevision,
    TeamRunRequest,
    TeamRunStatus,
    TeamRunView,
    TeamSpec,
    TeamSummary,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from agentos_server.agent_studio import AgentRepository, AgentRuntime
from agentos_server.database import audit_records, team_revisions, team_runs, workspaces
from agentos_server.guards import contains_secret, frame_untrusted_memory, redact_secrets
from agentos_server.observability import TraceRepository
from agentos_server.scheduler import now_ms


class TeamError(ValueError):
    def __init__(self, code: str, title: str, status: int = 422) -> None:
        super().__init__(title)
        self.code = code
        self.title = title
        self.status = status


def canonical_team_spec(spec: TeamSpec) -> tuple[str, str]:
    canonical = json.dumps(
        spec.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    revision = hashlib.sha256(canonical.encode("ascii")).hexdigest()
    return revision, canonical


def validate_delegation_graph(spec: TeamSpec) -> None:
    """Reject cyclic or depth-violating delegation graphs before persistence."""
    graph: dict[str, tuple[str, ...]] = {m.member_id: m.can_delegate_to for m in spec.members}
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError:
        raise TeamError(
            "cyclic_delegation",
            "Team delegation allowlist must be acyclic to prevent infinite loops",
            422,
        ) from None

    # Verify worst-case static path depth does not exceed max_delegation_depth
    memo: dict[str, int] = {}

    def max_depth(node: str) -> int:
        if node in memo:
            return memo[node]
        targets = graph.get(node, ())
        depth = 0 if not targets else 1 + max(max_depth(t) for t in targets)
        memo[node] = depth
        return depth

    for member_id in graph:
        if max_depth(member_id) > spec.budget.max_delegation_depth:
            raise TeamError(
                "delegation_depth_exceeded",
                f"Static delegation chain from '{member_id}' exceeds "
                f"max_delegation_depth={spec.budget.max_delegation_depth}",
                422,
            )


class TeamRepository:
    """Workspace-scoped immutable versioned Multi-Agent Team repository."""

    def __init__(self, db: AsyncConnection, workspace_id: str) -> None:
        self._db = db
        self._workspace = workspace_id

    @staticmethod
    def _row_to_revision(row: dict[str, Any]) -> TeamRevision:
        return TeamRevision(
            team_id=str(row["team_id"]),
            revision=str(row["revision"]),
            version=int(row["version"]),
            created_by=str(row["created_by"]),
            created_at=int(row["created_at"]),
            spec=TeamSpec.model_validate_json(str(row["canonical_spec"])),
        )

    @staticmethod
    def _row_to_summary(row: dict[str, Any]) -> TeamSummary:
        spec = TeamSpec.model_validate_json(str(row["canonical_spec"]))
        return TeamSummary(
            team_id=str(row["team_id"]),
            revision=str(row["revision"]),
            version=int(row["version"]),
            name=spec.name,
            description=spec.description,
            pattern=spec.pattern,
            member_count=len(spec.members),
            context_isolation=spec.context_isolation,
            require_approval_on_final=spec.require_approval_on_final,
            allow_paid=spec.allow_paid,
            created_at=int(row["created_at"]),
        )

    async def publish(
        self, team_id: str, spec: TeamSpec, *, actor_id: str, request_id: str
    ) -> tuple[TeamRevision, bool]:
        if contains_secret(spec.model_dump()):
            raise TeamError(
                "secret_detected", "Remove credentials and private keys before saving", 422
            )
        validate_delegation_graph(spec)

        # Resolve and pin every member agent inside THIS workspace (no cross-workspace refs).
        agent_repo = AgentRepository(self._db, self._workspace)
        pinned_members: list[TeamMemberSpec] = []
        for member in spec.members:
            resolved = await agent_repo.get(member.agent_id, member.agent_revision)
            if resolved is None:
                raise TeamError(
                    "member_agent_not_found",
                    f"Member agent '{member.agent_id}' not found in workspace",
                    404,
                )
            pinned_members.append(member.model_copy(update={"agent_revision": resolved.revision}))
        pinned_spec = spec.model_copy(update={"members": tuple(pinned_members)})
        revision, canonical = canonical_team_spec(pinned_spec)

        locked = await self._db.scalar(
            select(workspaces.c.id).where(workspaces.c.id == self._workspace).with_for_update()
        )
        if locked is None:
            raise TeamError("not_found", "Workspace not found", 404)

        existing = (
            (
                await self._db.execute(
                    select(team_revisions).where(
                        team_revisions.c.workspace_id == self._workspace,
                        team_revisions.c.team_id == team_id,
                        team_revisions.c.revision == revision,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        if existing is not None:
            return self._row_to_revision(dict(existing)), False

        max_ver = await self._db.scalar(
            select(func.max(team_revisions.c.version)).where(
                team_revisions.c.workspace_id == self._workspace,
                team_revisions.c.team_id == team_id,
            )
        )
        next_ver = int(max_ver or 0) + 1
        ts = await now_ms(self._db)
        await self._db.execute(
            team_revisions.insert().values(
                workspace_id=self._workspace,
                team_id=team_id,
                revision=revision,
                version=next_ver,
                name=pinned_spec.name,
                pattern=pinned_spec.pattern,
                canonical_spec=canonical,
                created_by=actor_id,
                created_at=ts,
            )
        )
        await self._db.execute(
            audit_records.insert().values(
                workspace_id=self._workspace,
                id=uuid4().hex,
                actor_id=actor_id,
                action="team.publish",
                resource_id=team_id,
                revision=revision,
                timestamp=str(ts),
            )
        )
        return (
            TeamRevision(
                team_id=team_id,
                revision=revision,
                version=next_ver,
                created_by=actor_id,
                created_at=ts,
                spec=pinned_spec,
            ),
            True,
        )

    async def get(self, team_id: str, revision: str | None = None) -> TeamRevision | None:
        stmt = select(team_revisions).where(
            team_revisions.c.workspace_id == self._workspace,
            team_revisions.c.team_id == team_id,
        )
        if revision is not None:
            stmt = stmt.where(team_revisions.c.revision == revision)
        else:
            stmt = stmt.order_by(team_revisions.c.version.desc()).limit(1)
        row = (await self._db.execute(stmt)).mappings().one_or_none()
        return self._row_to_revision(dict(row)) if row is not None else None

    async def list_teams(self, *, limit: int = 100) -> list[TeamSummary]:
        rows = (
            await self._db.execute(
                select(team_revisions)
                .where(team_revisions.c.workspace_id == self._workspace)
                .order_by(team_revisions.c.created_at.desc(), team_revisions.c.version.desc())
                .limit(max(1, min(limit * 4, 400)))
            )
        ).mappings()
        items: list[TeamSummary] = []
        seen: set[str] = set()
        for row in rows:
            tid = str(row["team_id"])
            if tid in seen:
                continue
            seen.add(tid)
            items.append(self._row_to_summary(dict(row)))
            if len(items) >= limit:
                break
        return items


class TeamRunRepository:
    def __init__(self, db: AsyncConnection, workspace_id: str) -> None:
        self._db = db
        self._workspace = workspace_id

    @staticmethod
    def _row_to_view(row: dict[str, Any]) -> TeamRunView:
        return TeamRunView(
            id=str(row["id"]),
            workspace_id=str(row["workspace_id"]),
            team_id=str(row["team_id"]),
            team_revision=str(row["team_revision"]),
            actor_id=str(row["actor_id"]),
            status=cast(TeamRunStatus, row["status"]),
            execution_mode=cast(
                Literal["offline_demo", "model_gateway", "mixed"], row["execution_mode"]
            ),
            task=str(row["task"]),
            budget_calls_limit=int(row["budget_calls_limit"]),
            budget_tokens_limit=int(row["budget_tokens_limit"]),
            budget_cost_nanos_limit=cast(int | None, row["budget_cost_nanos_limit"]),
            calls_used=int(row["calls_used"]),
            tokens_used=int(row["tokens_used"]),
            cost_nanos_used=cast(int | None, row["cost_nanos_used"]),
            max_delegation_depth=int(row["max_delegation_depth"]),
            max_handoffs=int(row["max_handoffs"]),
            shared_context=cast(dict[str, Scalar], dict(row["shared_context"] or {})),
            handoffs=[TeamHandoffRecord.model_validate(h) for h in (row["handoffs"] or [])],
            final_output=cast(str | None, row["final_output"]),
            error_code=cast(str | None, row["error_code"]),
            created_at=int(row["created_at"]),
            finished_at=cast(int | None, row["finished_at"]),
        )

    async def get(self, run_id: str) -> TeamRunView | None:
        row = (
            (
                await self._db.execute(
                    select(team_runs).where(
                        team_runs.c.workspace_id == self._workspace,
                        team_runs.c.id == run_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return self._row_to_view(dict(row)) if row is not None else None

    async def list_runs(self, *, limit: int = 50) -> list[TeamRunView]:
        rows = (
            await self._db.execute(
                select(team_runs)
                .where(team_runs.c.workspace_id == self._workspace)
                .order_by(team_runs.c.created_at.desc(), team_runs.c.id)
                .limit(max(1, min(limit, 200)))
            )
        ).mappings()
        return [self._row_to_view(dict(r)) for r in rows]


def _build_execution_stages(spec: TeamSpec) -> list[tuple[str, int, list[TeamMemberSpec]]]:
    """Build deterministic bounded stages (from_member, depth, members) for each pattern."""
    members = list(spec.members)
    if spec.pattern == "supervisor_specialist":
        sup = next(m for m in members if m.role == "supervisor")
        specs = [m for m in members if m.member_id != sup.member_id]
        # Respect explicit can_delegate_to if declared on supervisor; otherwise all specialists
        if sup.can_delegate_to:
            allowed = set(sup.can_delegate_to)
            delegated = [m for m in specs if m.member_id in allowed]
        else:
            delegated = specs
        if not delegated:
            raise TeamError(
                "delegation_denied",
                "Supervisor has no permitted specialist delegation targets",
                422,
            )
        return [
            ("user", 0, [sup]),
            (sup.member_id, 1, delegated),
            ("specialists", 2, [sup]),
        ]
    if spec.pattern == "parallel":
        return [("user", 0, members)]
    if spec.pattern == "researcher_reviewer":
        researchers = [m for m in members if m.role == "researcher"]
        reviewers = [m for m in members if m.role == "reviewer"]
        others = [m for m in members if m.role not in {"researcher", "reviewer"}]
        stages: list[tuple[str, int, list[TeamMemberSpec]]] = [
            ("user", 0, researchers),
            (researchers[0].member_id, 1, reviewers),
        ]
        if others:
            stages.append((reviewers[0].member_id, 2, others))
        return stages
    if spec.pattern == "developer_tester":
        devs = [m for m in members if m.role == "developer"]
        testers = [m for m in members if m.role == "tester"]
        others = [m for m in members if m.role not in {"developer", "tester"}]
        stages = [
            ("user", 0, devs),
            (devs[0].member_id, 1, testers),
        ]
        if others:
            stages.append((testers[0].member_id, 2, others))
        return stages
    if spec.pattern == "planner_executor":
        planners = [m for m in members if m.role == "planner"]
        executors = [m for m in members if m.role == "executor"]
        others = [m for m in members if m.role not in {"planner", "executor"}]
        stages = [
            ("user", 0, planners),
            (planners[0].member_id, 1, executors),
        ]
        if others:
            stages.append((executors[0].member_id, 2, others))
        return stages
    # Sequential pattern
    seq_stages: list[tuple[str, int, list[TeamMemberSpec]]] = []
    prev = "user"
    for idx, m in enumerate(members):
        seq_stages.append((prev, min(idx, spec.budget.max_delegation_depth), [m]))
        prev = m.member_id
    return seq_stages


def _member_context_view(
    spec: TeamSpec,
    member: TeamMemberSpec,
    shared_context: dict[str, Scalar],
    prev_handoffs: list[TeamHandoffRecord],
) -> dict[str, Any]:
    """Apply strict context isolation mode before handing context to a team member."""
    mode = spec.context_isolation
    if mode == "isolated":
        return {"isolation": "isolated", "shared_context": {}, "handoffs": []}
    if mode == "handoff_only":
        recent = [
            {
                "from": h.to_member,
                "role": h.role,
                "output": (h.output_summary or "")[:600],
            }
            for h in prev_handoffs[-3:]
            if h.status == "succeeded"
        ]
        return {"isolation": "handoff_only", "shared_context": {}, "handoffs": recent}
    # shared_read_only or shared_scoped: expose only permitted context_keys_read (or all if empty)
    allowed_keys = set(member.context_keys_read)
    visible = (
        {k: v for k, v in shared_context.items() if k in allowed_keys}
        if allowed_keys
        else dict(shared_context)
    )
    recent = [
        {"from": h.to_member, "role": h.role, "output": (h.output_summary or "")[:500]}
        for h in prev_handoffs[-3:]
        if h.status == "succeeded"
    ]
    return {"isolation": mode, "shared_context": visible, "handoffs": recent}


class TeamOrchestrator:
    """Bounded, durable, workspace-isolated multi-agent team runner."""

    def __init__(self, engine: AsyncEngine, runtime: AgentRuntime) -> None:
        self._engine = engine
        self._runtime = runtime
        self._cancel_flags: dict[tuple[str, str], asyncio.Event] = {}

    async def admit_and_run(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        idempotency_key: str,
        request: TeamRunRequest,
        request_id: str,
    ) -> tuple[TeamRunView, bool]:
        if contains_secret(request.model_dump()):
            raise TeamError(
                "secret_detected", "Remove credentials and private keys before submitting", 422
            )
        async with self._engine.begin() as db:
            team = await TeamRepository(db, workspace_id).get(
                request.team_id, request.team_revision
            )
            if team is None:
                raise TeamError("not_found", "Team revision not found", 404)
            # Check idempotency
            existing = (
                (
                    await db.execute(
                        select(team_runs).where(
                            team_runs.c.workspace_id == workspace_id,
                            team_runs.c.actor_id == actor_id,
                            team_runs.c.idempotency_key == idempotency_key,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
            if existing is not None:
                if (
                    existing["team_id"] != team.team_id
                    or existing["team_revision"] != team.revision
                    or existing["task"] != request.task
                ):
                    raise TeamError(
                        "idempotency_conflict",
                        "Idempotency key is tied to a different team run request",
                        409,
                    )
                return TeamRunRepository._row_to_view(dict(existing)), False

            # Determine aggregate execution mode across members
            agent_repo = AgentRepository(db, workspace_id)
            modes: set[str] = set()
            for m in team.spec.members:
                ag = await agent_repo.get(m.agent_id, m.agent_revision)
                if ag is None:
                    raise TeamError("member_agent_not_found", "Member agent missing", 404)
                modes.add(ag.spec.execution_mode)
            agg_mode: Literal["offline_demo", "model_gateway", "mixed"] = (
                "mixed"
                if len(modes) > 1
                else cast(Literal["offline_demo", "model_gateway"], next(iter(modes)))
            )

            run_id = uuid4().hex
            ts = await now_ms(db)
            try:
                await db.execute(
                    team_runs.insert().values(
                        workspace_id=workspace_id,
                        id=run_id,
                        team_id=team.team_id,
                        team_revision=team.revision,
                        actor_id=actor_id,
                        idempotency_key=idempotency_key,
                        status="running",
                        execution_mode=agg_mode,
                        task=request.task,
                        budget_calls_limit=team.spec.budget.max_total_calls,
                        budget_tokens_limit=team.spec.budget.max_total_tokens,
                        budget_cost_nanos_limit=team.spec.budget.max_total_cost_nanos,
                        calls_used=0,
                        tokens_used=0,
                        cost_nanos_used=0,
                        max_delegation_depth=team.spec.budget.max_delegation_depth,
                        max_handoffs=team.spec.budget.max_handoffs,
                        shared_context=dict(request.initial_context),
                        handoffs=[],
                        final_output=None,
                        error_code=None,
                        created_at=ts,
                        finished_at=None,
                    )
                )
            except IntegrityError:
                raise TeamError(
                    "idempotency_conflict", "Duplicate concurrent idempotency key", 409
                ) from None

        result = await self._execute(
            workspace_id=workspace_id,
            actor_id=actor_id,
            run_id=run_id,
            request_id=request_id,
            approved_final=False,
        )
        return result, True

    async def _execute(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        run_id: str,
        request_id: str,
        approved_final: bool,
    ) -> TeamRunView:
        async with self._engine.connect() as db:
            run_view = await TeamRunRepository(db, workspace_id).get(run_id)
            if run_view is None:
                raise TeamError("not_found", "Team run not found", 404)
            team = await TeamRepository(db, workspace_id).get(
                run_view.team_id, run_view.team_revision
            )
            if team is None:
                raise TeamError("not_found", "Team revision not found", 404)
            agent_repo = AgentRepository(db, workspace_id)
            member_agents: dict[str, AgentRevision] = {}
            for m in team.spec.members:
                ag = await agent_repo.get(m.agent_id, m.agent_revision)
                if ag is None:
                    raise TeamError("member_agent_not_found", "Member agent missing", 404)
                member_agents[m.member_id] = ag

        spec = team.spec
        stages = _build_execution_stages(spec)
        handoffs: list[TeamHandoffRecord] = list(run_view.handoffs)
        shared_context: dict[str, Scalar] = dict(run_view.shared_context)
        calls_used = run_view.calls_used
        tokens_used = run_view.tokens_used
        cost_nanos_used: int | None = run_view.cost_nanos_used

        cancel_ev = asyncio.Event()
        self._cancel_flags[(workspace_id, run_id)] = cancel_ev
        completed_seqs = {h.seq for h in handoffs if h.status == "succeeded"}
        # Flatten ordered stage slots so recovery skips committed succeeded handoffs.
        planned_slots: list[tuple[int, str, int, list[TeamMemberSpec]]] = []
        seq_cursor = 1
        for from_member, depth, stage_members in stages:
            planned_slots.append((seq_cursor, from_member, depth, stage_members))
            seq_cursor += len(stage_members)

        error_code: str | None = None

        async def _persist_progress(
            new_status: TeamRunStatus,
            final_text: str | None = None,
            err: str | None = None,
            done: bool = False,
        ) -> TeamRunView:
            async with self._engine.begin() as db:
                ts = await now_ms(db)
                await db.execute(
                    team_runs.update()
                    .where(team_runs.c.workspace_id == workspace_id, team_runs.c.id == run_id)
                    .values(
                        status=new_status,
                        calls_used=calls_used,
                        tokens_used=tokens_used,
                        cost_nanos_used=cost_nanos_used,
                        shared_context=shared_context,
                        handoffs=[h.model_dump(mode="json") for h in handoffs],
                        final_output=final_text,
                        error_code=err,
                        finished_at=ts if done else None,
                    )
                )
                updated = await TeamRunRepository(db, workspace_id).get(run_id)
                assert updated is not None
                return updated

        try:
            async with asyncio.timeout(spec.budget.timeout_seconds):
                for base_seq, from_member, depth, stage_members in planned_slots:
                    if cancel_ev.is_set():
                        return await _persist_progress("cancelled", done=True)
                    if depth > spec.budget.max_delegation_depth:
                        error_code = "team_delegation_depth_exceeded"
                        return await _persist_progress("failed", err=error_code, done=True)

                    pending_members = [
                        (base_seq + idx, m)
                        for idx, m in enumerate(stage_members)
                        if (base_seq + idx) not in completed_seqs
                    ]
                    if not pending_members:
                        continue

                    # Pre-flight team-wide budget & handoff bounds check BEFORE executing stage
                    if len(handoffs) + len(pending_members) > spec.budget.max_handoffs:
                        error_code = "team_handoff_limit"
                        return await _persist_progress("failed", err=error_code, done=True)
                    if calls_used + len(pending_members) > spec.budget.max_total_calls:
                        error_code = "team_budget_exhausted"
                        return await _persist_progress("failed", err=error_code, done=True)
                    if tokens_used >= spec.budget.max_total_tokens:
                        error_code = "team_budget_exhausted"
                        return await _persist_progress("failed", err=error_code, done=True)
                    if (
                        spec.budget.max_total_cost_nanos is not None
                        and cost_nanos_used is not None
                        and cost_nanos_used > spec.budget.max_total_cost_nanos
                    ):
                        error_code = "team_budget_exhausted"
                        return await _persist_progress("failed", err=error_code, done=True)

                    stage_cost_used = cost_nanos_used

                    async def _run_member(
                        seq_no: int,
                        member: TeamMemberSpec,
                        sender: str = from_member,
                        cur_depth: int = depth,
                        used_nanos: int | None = stage_cost_used,
                    ) -> tuple[TeamHandoffRecord, dict[str, Scalar]]:
                        agent = member_agents[member.member_id]
                        ctx_view = _member_context_view(spec, member, shared_context, handoffs)
                        ctx_json = json.dumps(ctx_view, ensure_ascii=False)
                        envelope, _ = frame_untrusted_memory(
                            f"Team '{spec.name}' ({spec.pattern}) | Role: {member.role} "
                            f"| Delegated by: {sender}\nTask: {run_view.task}",
                            [{"source": "team_handoff_context", "content": ctx_json}],
                        )
                        prompt_text = json.dumps(envelope, ensure_ascii=False)[:8000]
                        remaining_cost: int | None = None
                        if spec.budget.max_total_cost_nanos is not None and used_nanos is not None:
                            remaining_cost = max(0, spec.budget.max_total_cost_nanos - used_nanos)

                        async with self._engine.connect() as db:
                            started_ts = await now_ms(db)
                        t0 = time.perf_counter()
                        (
                            m_status,
                            m_mode,
                            m_reply,
                            _m_struct,
                            m_tools,
                            _m_timeline,
                            m_meta,
                        ) = await self._runtime.execute_standalone(
                            workspace_id=workspace_id,
                            actor_id=actor_id,
                            agent=agent,
                            message=prompt_text,
                            request_id=f"{run_id[:16]}{seq_no:04x}",
                            max_cost_nanos_override=remaining_cost,
                            force_disallow_paid=not spec.allow_paid,
                            approved=approved_final,
                            cancel_event=cancel_ev,
                        )
                        elapsed = max(0, int((time.perf_counter() - t0) * 1000))
                        async with self._engine.begin() as db:
                            finished_ts = await now_ms(db)
                            await TraceRepository(db, workspace_id).record_span(
                                trace_id=run_id,
                                name=f"team_handoff:{member.member_id}",
                                kind="step",
                                status="ok" if m_status == "succeeded" else "error",
                                started_at=started_ts,
                                ended_at=finished_ts,
                                attributes={
                                    "team_id": spec.name[:48],
                                    "member_id": member.member_id,
                                    "role": member.role,
                                    "depth": cur_depth,
                                    "status": m_status,
                                },
                            )

                        writes: dict[str, Scalar] = {}
                        written_keys: list[str] = []
                        if m_status == "succeeded" and m_reply:
                            safe_out = redact_secrets(m_reply)[:500]
                            if spec.context_isolation == "shared_scoped":
                                for key in member.context_keys_write:
                                    writes[key] = safe_out
                                    written_keys.append(key)

                        rec_status: Literal[
                            "succeeded", "failed", "blocked", "waiting_approval", "cancelled"
                        ] = (
                            "succeeded"
                            if m_status == "succeeded"
                            else (
                                "waiting_approval"
                                if m_status == "waiting_approval"
                                else (
                                    "cancelled"
                                    if m_status == "cancelled"
                                    else (
                                        "blocked"
                                        if m_meta.get("error_code")
                                        in {"paid_authorization_required", "model_egress_denied"}
                                        else "failed"
                                    )
                                )
                            )
                        )
                        rec = TeamHandoffRecord(
                            seq=seq_no,
                            from_member=sender,
                            to_member=member.member_id,
                            agent_id=agent.agent_id,
                            agent_revision=agent.revision,
                            role=member.role,
                            depth=cur_depth,
                            status=rec_status,
                            execution_mode=m_mode,
                            task_summary=run_view.task[:200],
                            output_summary=redact_secrets(m_reply)[:1000] if m_reply else None,
                            context_keys_written=written_keys,
                            tool_calls=m_tools,
                            provider=cast(str | None, m_meta.get("provider")),
                            model=cast(str | None, m_meta.get("model")),
                            input_tokens=cast(int | None, m_meta.get("input_tokens")),
                            output_tokens=cast(int | None, m_meta.get("output_tokens")),
                            charged_nanos=cast(int | None, m_meta.get("charged_nanos")),
                            elapsed_ms=elapsed,
                            error_code=cast(str | None, m_meta.get("error_code")),
                            started_at=started_ts,
                            finished_at=finished_ts,
                        )
                        return rec, writes

                    # Execute members in stage in parallel (bounded by stage size <= 8)
                    stage_results = await asyncio.gather(
                        *[_run_member(seq_no, mem) for seq_no, mem in pending_members]
                    )
                    stage_failed_code: str | None = None
                    stage_waiting = False
                    stage_cancelled = False
                    for rec, writes in stage_results:
                        handoffs.append(rec)
                        calls_used += 1
                        tokens_used += int(rec.input_tokens or 0) + int(rec.output_tokens or 0)
                        if rec.charged_nanos is None:
                            cost_nanos_used = None
                        elif cost_nanos_used is not None:
                            cost_nanos_used += rec.charged_nanos
                        if writes:
                            shared_context.update(writes)
                        if rec.status == "waiting_approval":
                            stage_waiting = True
                        elif rec.status == "cancelled":
                            stage_cancelled = True
                        elif rec.status != "succeeded" and stage_failed_code is None:
                            stage_failed_code = rec.error_code or "member_failed"

                    # Durable checkpoint commit after every stage!
                    if stage_cancelled:
                        return await _persist_progress("cancelled", done=True)
                    if stage_waiting:
                        return await _persist_progress("waiting_approval", done=False)
                    if stage_failed_code is not None:
                        return await _persist_progress("failed", err=stage_failed_code, done=True)
                    if tokens_used > spec.budget.max_total_tokens or (
                        spec.budget.max_total_cost_nanos is not None
                        and cost_nanos_used is not None
                        and cost_nanos_used > spec.budget.max_total_cost_nanos
                    ):
                        return await _persist_progress(
                            "failed", err="team_budget_exhausted", done=True
                        )
                    await _persist_progress("running", done=False)

                # Optional final human approval gate before finalizing team output
                if spec.require_approval_on_final and not approved_final:
                    return await _persist_progress("waiting_approval", done=False)

                final_parts = [
                    f"[{h.to_member} ({h.role})]: {h.output_summary}"
                    for h in handoffs
                    if h.status == "succeeded" and h.output_summary
                ]
                final_output = "\n\n".join(final_parts)
                return await _persist_progress("succeeded", final_text=final_output, done=True)
        except TimeoutError:
            return await _persist_progress("failed", err="team_timeout", done=True)
        finally:
            self._cancel_flags.pop((workspace_id, run_id), None)

    async def cancel_run(self, workspace_id: str, run_id: str) -> TeamRunView:
        ev = self._cancel_flags.get((workspace_id, run_id))
        if ev is not None:
            ev.set()
        async with self._engine.begin() as db:
            repo = TeamRunRepository(db, workspace_id)
            run = await repo.get(run_id)
            if run is None:
                raise TeamError("not_found", "Team run not found", 404)
            if run.status in {"succeeded", "failed", "cancelled"}:
                raise TeamError("run_terminal", "Team run already reached a terminal state", 409)
            ts = await now_ms(db)
            await db.execute(
                team_runs.update()
                .where(team_runs.c.workspace_id == workspace_id, team_runs.c.id == run_id)
                .values(status="cancelled", finished_at=ts)
            )
            updated = await repo.get(run_id)
            assert updated is not None
            return updated

    async def decide_approval(
        self,
        workspace_id: str,
        actor_id: str,
        run_id: str,
        decision: TeamApprovalDecision,
        request_id: str,
    ) -> TeamRunView:
        async with self._engine.begin() as db:
            repo = TeamRunRepository(db, workspace_id)
            run = await repo.get(run_id)
            if run is None:
                raise TeamError("not_found", "Team run not found", 404)
            if run.status != "waiting_approval":
                raise TeamError("approval_not_pending", "Team run is not waiting for approval", 409)
            ts = await now_ms(db)
            await db.execute(
                audit_records.insert().values(
                    workspace_id=workspace_id,
                    id=uuid4().hex,
                    actor_id=actor_id,
                    action=f"team.approval.{decision.decision}",
                    resource_id=run_id,
                    revision=run.team_revision,
                    timestamp=str(ts),
                )
            )
            if decision.decision == "deny":
                await db.execute(
                    team_runs.update()
                    .where(team_runs.c.workspace_id == workspace_id, team_runs.c.id == run_id)
                    .values(status="failed", error_code="approval_denied", finished_at=ts)
                )
                updated = await repo.get(run_id)
                assert updated is not None
                return updated
            # Remove any waiting_approval handoffs so resume executes them cleanly
            clean_handoffs = [
                h.model_dump(mode="json") for h in run.handoffs if h.status == "succeeded"
            ]
            await db.execute(
                team_runs.update()
                .where(team_runs.c.workspace_id == workspace_id, team_runs.c.id == run_id)
                .values(status="running", handoffs=clean_handoffs)
            )

        return await self._execute(
            workspace_id=workspace_id,
            actor_id=actor_id,
            run_id=run_id,
            request_id=request_id,
            approved_final=True,
        )

    async def resume_run(
        self, workspace_id: str, actor_id: str, run_id: str, request_id: str
    ) -> TeamRunView:
        """Durable recovery: resume from last committed succeeded handoff checkpoint."""
        async with self._engine.begin() as db:
            repo = TeamRunRepository(db, workspace_id)
            run = await repo.get(run_id)
            if run is None:
                raise TeamError("not_found", "Team run not found", 404)
            if run.status == "succeeded":
                return run
            if run.status == "waiting_approval":
                raise TeamError(
                    "approval_required", "Approve the pending gate before resuming", 409
                )
            clean_handoffs = [
                h.model_dump(mode="json") for h in run.handoffs if h.status == "succeeded"
            ]
            await db.execute(
                team_runs.update()
                .where(team_runs.c.workspace_id == workspace_id, team_runs.c.id == run_id)
                .values(
                    status="running", error_code=None, handoffs=clean_handoffs, finished_at=None
                )
            )
        return await self._execute(
            workspace_id=workspace_id,
            actor_id=actor_id,
            run_id=run_id,
            request_id=request_id,
            approved_final=False,
        )
