"""Agent Studio versioned repository, portable bundles, A2A cards, and real AgentRuntime."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

from agentos.agents import (
    A2AAgentCard,
    A2ASkill,
    AgentDuplicateRequest,
    AgentExecutionMode,
    AgentRevision,
    AgentSpec,
    AgentSummary,
    PlaygroundApprovalRequest,
    PlaygroundReport,
    PlaygroundSessionCreate,
    PlaygroundSessionDetail,
    PlaygroundSessionView,
    PlaygroundStreamEvent,
    PlaygroundTurnRequest,
    PlaygroundTurnView,
    PortableAgentBundle,
    TimelineStep,
    ToolCallTrace,
    TurnDiagnosis,
    TurnStatus,
)
from agentos.memory import MemoryQuery, MemoryWrite, StatePatch
from agentos.models import (
    Continuation,
    ModelRequest,
    ObjectSpec,
    Scalar,
    ToolExchange,
    ToolSpec,
)
from agentos.tools import ToolInput, ToolOutput
from agentos.workflows import (
    Approval,
    FixtureAgent,
    Node,
    RoutingMode,
    WorkflowSpec,
)
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from agentos_server.broker import BUILTINS, ToolRegistry, ToolSchemaDriftError
from agentos_server.broker import digest as canonical_digest
from agentos_server.database import (
    agent_revisions,
    audit_records,
    playground_sessions,
    playground_turns,
    workspaces,
)
from agentos_server.guards import (
    contains_secret,
    detect_prompt_injection,
    frame_untrusted_memory,
    redact_secrets,
)
from agentos_server.memory import Conflict, MemoryStore
from agentos_server.observability import TraceRepository
from agentos_server.providers.config import ProviderError
from agentos_server.providers.gateway import ModelGateway
from agentos_server.providers.ledger import inspect_usage
from agentos_server.scheduler import now_ms
from agentos_server.vector import Qdrant, retrieve
from agentos_server.workflow import compile_workflow


class AgentStudioError(ValueError):
    def __init__(self, code: str, title: str, status: int = 422) -> None:
        super().__init__(title)
        self.code = code
        self.title = title
        self.status = status


def _format_usd(nanos: int | None) -> str | None:
    if nanos is None:
        return None
    return format(Decimal(nanos).scaleb(-9), "f")


def canonical_agent_spec(spec: AgentSpec) -> tuple[str, str]:
    canonical = json.dumps(
        spec.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    revision = hashlib.sha256(canonical.encode("ascii")).hexdigest()
    return revision, canonical


def export_agent_bundle(revision: AgentRevision) -> PortableAgentBundle:
    spec = revision.spec
    routes = (spec.model_route,) if spec.model_route else ()
    requires_approval = (
        spec.approval.require_approval
        or bool(spec.approval.approval_tools)
        or "publish_report" in spec.tools
    )
    rev_hash, _ = canonical_agent_spec(spec)
    return PortableAgentBundle(
        bundle_version=1,
        agent_id=revision.agent_id,
        revision=rev_hash,
        sha256=rev_hash,
        required_tools=tuple(sorted(set(spec.tools))),
        required_model_routes=routes,
        requires_approval=requires_approval,
        spec=spec,
    )


def verify_agent_bundle(bundle: PortableAgentBundle) -> str:
    rev_hash, _ = canonical_agent_spec(bundle.spec)
    if bundle.sha256 != rev_hash or bundle.revision != rev_hash:
        raise AgentStudioError(
            "bundle_digest_mismatch",
            "Portable agent bundle digest does not match compiled agent profile",
            422,
        )
    expected_tools = tuple(sorted(set(bundle.spec.tools)))
    expected_routes = (bundle.spec.model_route,) if bundle.spec.model_route else ()
    expected_approval = (
        bundle.spec.approval.require_approval
        or bool(bundle.spec.approval.approval_tools)
        or "publish_report" in bundle.spec.tools
    )
    if (
        bundle.required_tools != expected_tools
        or bundle.required_model_routes != expected_routes
        or bundle.requires_approval != expected_approval
    ):
        raise AgentStudioError(
            "bundle_metadata_mismatch",
            "Portable agent bundle requirements differ from the agent specification",
            422,
        )
    return rev_hash


def build_a2a_agent_card(rev: AgentRevision) -> A2AAgentCard:
    spec = rev.spec
    skills = [
        A2ASkill(
            id=f"{rev.agent_id}-primary",
            name=spec.role,
            description=spec.description or f"{spec.name} ({spec.role})",
            tags=list(spec.tags) or [spec.execution_mode, spec.routing_mode],
        )
    ]
    for tool in spec.tools:
        skills.append(
            A2ASkill(
                id=f"{rev.agent_id}-tool-{tool}",
                name=f"Tool: {tool}",
                description=f"Authorized AgentOS tool capability '{tool}'.",
                tags=["tool", tool],
            )
        )
    return A2AAgentCard(
        name=spec.name,
        description=spec.description or f"AgentOS agent ({spec.role})",
        version=f"v{rev.version}-{rev.revision[:10]}",
        capabilities={
            "streaming": True,
            "structured_output": spec.structured_output is not None,
            "persistent_memory": spec.memory.enabled,
            "human_approval_gate": (
                spec.approval.require_approval
                or bool(spec.approval.approval_tools)
                or "publish_report" in spec.tools
            ),
            "tools": bool(spec.tools),
            "paid_models_allowed": spec.allow_paid,
        },
        skills=skills,
        agentos_metadata={
            "agent_id": rev.agent_id,
            "revision": rev.revision,
            "version": rev.version,
            "execution_mode": spec.execution_mode,
            "routing_mode": spec.routing_mode,
            "max_steps": spec.budget.max_steps,
            "max_tokens_per_run": spec.budget.max_tokens_per_run,
        },
    )


def compile_agent_workflow_preview(agent_id: str, spec: AgentSpec) -> WorkflowSpec:
    """Compile an Agent Studio profile into a valid bounded AgentOS WorkflowSpec preview."""
    base_tool: tuple[Any, ...] = (spec.tools[0],) if spec.tools else ()
    tool_pin = spec.tool_revisions.get(spec.tools[0]) if spec.tools else None
    needs_durable_gate = "publish_report" in base_tool or spec.approval.require_approval
    nodes: list[Node] = []
    if needs_durable_gate:
        prep_id = f"{agent_id[:48]}-prep"
        gate_id = f"{agent_id[:48]}-gate"
        exec_id = f"{agent_id[:48]}-exec"
        nodes.append(
            FixtureAgent(
                kind="fixture_agent",
                id=prep_id,
                required_terms=("migration", "rollback"),
                memory_query=spec.memory.default_query if spec.memory.enabled else None,
                model_route=spec.model_route if spec.execution_mode == "model_gateway" else None,
                routing_mode=spec.routing_mode
                if spec.execution_mode == "model_gateway" and spec.model_route
                else None,
            )
        )
        nodes.append(
            Approval(
                kind="approval",
                id=gate_id,
                depends_on=(prep_id,),
                mode="durable",
                action=spec.tools[0] if spec.tools else "agent_action",
                ttl_seconds=spec.approval.ttl_seconds,
            )
        )
        nodes.append(
            FixtureAgent(
                kind="fixture_agent",
                id=exec_id,
                depends_on=(gate_id,),
                tools=base_tool,
                tool_revision=tool_pin,
                required_terms=("migration",),
            )
        )
        output_id = exec_id
    else:
        exec_id = agent_id
        nodes.append(
            FixtureAgent(
                kind="fixture_agent",
                id=exec_id,
                tools=base_tool,
                tool_revision=tool_pin,
                memory_query=spec.memory.default_query if spec.memory.enabled else None,
                required_terms=("migration", "rollback"),
                model_route=spec.model_route if spec.execution_mode == "model_gateway" else None,
                routing_mode=spec.routing_mode
                if spec.execution_mode == "model_gateway" and spec.model_route
                else None,
            )
        )
        output_id = exec_id

    wf = WorkflowSpec(
        schema_version=1,
        nodes=tuple(nodes),
        output=output_id,
        max_tool_calls=min(8, max(len(base_tool), spec.budget.max_tool_calls)),
        timeout_seconds=spec.budget.timeout_seconds,
        max_attempts=3,
        max_model_calls=min(8, max(len(nodes), 2)),
    )
    compile_workflow(wf)
    return wf


def _diagnose_turn(
    status: TurnStatus, error_code: str | None, execution_mode: AgentExecutionMode
) -> TurnDiagnosis:
    if status == "succeeded":
        if execution_mode == "offline_demo":
            return TurnDiagnosis(
                category="offline_demo",
                summary="Completed deterministic offline demonstration with zero model spend.",
                remediations=[
                    "Switch execution_mode to 'model_gateway' with a configured local route "
                    "to run real LLM inference."
                ],
            )
        return TurnDiagnosis(
            category="healthy",
            summary="Agent turn completed via Model Gateway with verified accounting.",
            remediations=["Inspect Timeline and Usage tabs or export a SHA-256 execution report."],
        )
    if status == "waiting_approval":
        return TurnDiagnosis(
            category="approval_pending",
            summary="Execution paused at a human approval gate before running protected actions.",
            remediations=[
                "Approve or deny this turn in the Playground or Approvals view to continue "
                "or abort."
            ],
        )
    if status == "cancelled":
        return TurnDiagnosis(
            category="cancelled",
            summary="Agent turn was cancelled by operator request.",
            remediations=["Use Retry to start a clean linked attempt."],
        )
    code = error_code or "execution_error"
    hints: dict[str, tuple[str, list[str]]] = {
        "gateway_unavailable": (
            "gateway_unavailable",
            [
                "Restart AgentOS with --enable-gateway and a private gateway.json, "
                "or switch the agent to offline_demo."
            ],
        ),
        "paid_authorization_required": (
            "budget_policy",
            [
                "Paid model dispatch is blocked by default. Choose a free/local route, or "
                "enable allow_paid with an explicit max_cost_nanos_per_run cap."
            ],
        ),
        "model_egress_denied": (
            "privacy_policy",
            [
                "Private actor memory cannot be sent to a public model route. Bind the agent "
                "to a local (127.0.0.1) route or disable persistent memory."
            ],
        ),
        "approval_denied": (
            "approval_denied",
            ["Human reviewer denied the pending approval request. No gated tool executed."],
        ),
        "tool_denied": (
            "tool_policy",
            [
                "Verify the tool is enabled in GET /api/v1/tools, pinned in tool_revisions "
                "(for MCP/plugins), and permitted by agent capabilities."
            ],
        ),
        "agent_budget_exhausted": (
            "budget_policy",
            [
                "Agent reached its configured max_tokens_per_run, max_tool_calls, or max_steps "
                "limit. Increase limits or shorten prompts."
            ],
        ),
        "secret_detected": (
            "secret_guard",
            ["Remove API keys, tokens, or private keys from messages or memory before retrying."],
        ),
    }
    if code in hints:
        cat, rem = hints[code]
        return TurnDiagnosis(category=cat, summary=f"Turn failed ({code}).", remediations=rem)
    if code.startswith("model_"):
        return TurnDiagnosis(
            category="model_gateway_error",
            summary=f"Model Gateway rejected or failed the request ({code}).",
            remediations=[
                "Inspect Model Gateway health, budget snapshot, and dry-run routing explanation "
                "before retrying."
            ],
        )
    return TurnDiagnosis(
        category="execution_error",
        summary=f"Agent turn failed with error '{code}'.",
        remediations=["Inspect the Timeline and Tool Calls tabs, fix configuration, and retry."],
    )


class AgentRepository:
    """Workspace-scoped immutable versioned agent profile storage."""

    def __init__(self, connection: AsyncConnection, workspace_id: str) -> None:
        self._db = connection
        self._workspace = workspace_id

    @staticmethod
    def _row_to_revision(row: dict[str, Any]) -> AgentRevision:
        return AgentRevision(
            agent_id=str(row["agent_id"]),
            revision=str(row["revision"]),
            version=int(row["version"]),
            created_by=str(row["created_by"]),
            created_at=int(row["created_at"]),
            spec=AgentSpec.model_validate_json(str(row["canonical_spec"])),
        )

    @staticmethod
    def _row_to_summary(row: dict[str, Any]) -> AgentSummary:
        spec = AgentSpec.model_validate_json(str(row["canonical_spec"]))
        return AgentSummary(
            agent_id=str(row["agent_id"]),
            revision=str(row["revision"]),
            version=int(row["version"]),
            name=spec.name,
            role=spec.role,
            description=spec.description,
            execution_mode=spec.execution_mode,
            model_route=spec.model_route,
            routing_mode=spec.routing_mode,
            allow_paid=spec.allow_paid,
            tool_count=len(spec.tools),
            memory_enabled=spec.memory.enabled,
            requires_approval=(
                spec.approval.require_approval
                or bool(spec.approval.approval_tools)
                or "publish_report" in spec.tools
            ),
            created_at=int(row["created_at"]),
        )

    async def publish(
        self, agent_id: str, spec: AgentSpec, *, actor_id: str, request_id: str
    ) -> tuple[AgentRevision, bool]:
        if contains_secret(spec.model_dump()):
            raise AgentStudioError(
                "secret_detected", "Remove credentials and private keys before saving", 422
            )
        revision, canonical = canonical_agent_spec(spec)
        # Serialize version numbering per workspace.
        locked = await self._db.scalar(
            select(workspaces.c.id).where(workspaces.c.id == self._workspace).with_for_update()
        )
        if locked is None:
            raise AgentStudioError("not_found", "Workspace not found", 404)

        existing = (
            (
                await self._db.execute(
                    select(agent_revisions).where(
                        agent_revisions.c.workspace_id == self._workspace,
                        agent_revisions.c.agent_id == agent_id,
                        agent_revisions.c.revision == revision,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        if existing is not None:
            return self._row_to_revision(dict(existing)), False

        max_ver = await self._db.scalar(
            select(func.max(agent_revisions.c.version)).where(
                agent_revisions.c.workspace_id == self._workspace,
                agent_revisions.c.agent_id == agent_id,
            )
        )
        next_version = int(max_ver or 0) + 1
        created_at = await now_ms(self._db)
        await self._db.execute(
            agent_revisions.insert().values(
                workspace_id=self._workspace,
                agent_id=agent_id,
                revision=revision,
                version=next_version,
                name=spec.name,
                role=spec.role,
                canonical_spec=canonical,
                created_by=actor_id,
                created_at=created_at,
            )
        )
        await self._db.execute(
            audit_records.insert().values(
                workspace_id=self._workspace,
                id=uuid4().hex,
                actor_id=actor_id,
                action="agent.publish",
                resource_id=agent_id,
                revision=revision,
                timestamp=str(created_at),
            )
        )
        return (
            AgentRevision(
                agent_id=agent_id,
                revision=revision,
                version=next_version,
                created_by=actor_id,
                created_at=created_at,
                spec=spec,
            ),
            True,
        )

    async def get(self, agent_id: str, revision: str | None = None) -> AgentRevision | None:
        stmt = select(agent_revisions).where(
            agent_revisions.c.workspace_id == self._workspace,
            agent_revisions.c.agent_id == agent_id,
        )
        if revision is not None:
            stmt = stmt.where(agent_revisions.c.revision == revision)
        else:
            stmt = stmt.order_by(agent_revisions.c.version.desc()).limit(1)
        row = (await self._db.execute(stmt)).mappings().one_or_none()
        return self._row_to_revision(dict(row)) if row is not None else None

    async def list_agents(
        self, *, latest_only: bool = True, limit: int = 100
    ) -> list[AgentSummary]:
        rows = (
            await self._db.execute(
                select(agent_revisions)
                .where(agent_revisions.c.workspace_id == self._workspace)
                .order_by(agent_revisions.c.created_at.desc(), agent_revisions.c.version.desc())
                .limit(max(1, min(limit * 4 if latest_only else limit, 400)))
            )
        ).mappings()
        items: list[AgentSummary] = []
        seen: set[str] = set()
        for row in rows:
            aid = str(row["agent_id"])
            if latest_only and aid in seen:
                continue
            seen.add(aid)
            items.append(self._row_to_summary(dict(row)))
            if len(items) >= limit:
                break
        return items

    async def list_revisions(self, agent_id: str) -> list[AgentRevision]:
        rows = (
            await self._db.execute(
                select(agent_revisions)
                .where(
                    agent_revisions.c.workspace_id == self._workspace,
                    agent_revisions.c.agent_id == agent_id,
                )
                .order_by(agent_revisions.c.version.desc())
            )
        ).mappings()
        return [self._row_to_revision(dict(row)) for row in rows]

    async def duplicate(
        self,
        source_agent_id: str,
        source_revision: str | None,
        req: AgentDuplicateRequest,
        *,
        actor_id: str,
        request_id: str,
    ) -> AgentRevision:
        source = await self.get(source_agent_id, source_revision)
        if source is None:
            raise AgentStudioError("not_found", "Source agent not found", 404)
        new_name = req.new_name or f"{source.spec.name} (Copy)"
        cloned_spec = source.spec.model_copy(update={"name": new_name[:128]})
        created, _ = await self.publish(
            req.new_agent_id, cloned_spec, actor_id=actor_id, request_id=request_id
        )
        return created


class PlaygroundRepository:
    """Workspace- and actor-scoped Playground sessions and turn history."""

    def __init__(self, db: AsyncConnection, workspace_id: str, actor_id: str) -> None:
        self._db = db
        self._workspace = workspace_id
        self._actor = actor_id

    @staticmethod
    def _row_to_turn(row: dict[str, Any]) -> PlaygroundTurnView:
        return PlaygroundTurnView(
            id=str(row["id"]),
            session_id=str(row["session_id"]),
            turn_index=int(row["turn_index"]),
            agent_id=str(row["agent_id"]),
            agent_revision=str(row["agent_revision"]),
            status=cast(TurnStatus, row["status"]),
            execution_mode=cast(AgentExecutionMode, row["execution_mode"]),
            user_message=str(row["user_message"]),
            assistant_message=cast(str | None, row["assistant_message"]),
            structured_output=cast(dict[str, Scalar] | None, row["structured_output"]),
            tool_calls=[ToolCallTrace.model_validate(item) for item in (row["tool_calls"] or [])],
            timeline=[TimelineStep.model_validate(item) for item in (row["timeline"] or [])],
            diagnosis=(
                TurnDiagnosis.model_validate(row["diagnosis"])
                if row["diagnosis"] is not None
                else None
            ),
            provider=cast(str | None, row["provider"]),
            model=cast(str | None, row["model"]),
            routing_mode=cast(str | None, row["routing_mode"]),
            model_request_id=cast(str | None, row["model_request_id"]),
            input_tokens=cast(int | None, row["input_tokens"]),
            output_tokens=cast(int | None, row["output_tokens"]),
            charged_nanos=cast(int | None, row["charged_nanos"]),
            cost_usd=cast(str | None, row["cost_usd"]),
            elapsed_ms=cast(int | None, row["elapsed_ms"]),
            error_code=cast(str | None, row["error_code"]),
            parent_turn_id=cast(str | None, row["parent_turn_id"]),
            created_at=int(row["created_at"]),
            finished_at=cast(int | None, row["finished_at"]),
        )

    async def create_session(self, req: PlaygroundSessionCreate) -> PlaygroundSessionView:
        agent = await AgentRepository(self._db, self._workspace).get(
            req.agent_id, req.agent_revision
        )
        if agent is None:
            raise AgentStudioError("not_found", "Agent revision not found", 404)
        session_id = uuid4().hex
        state_sid = req.state_session_id or f"pg-{session_id[:16]}"
        ts = await now_ms(self._db)
        title = (req.title or f"{agent.spec.name} session")[:128]
        await self._db.execute(
            playground_sessions.insert().values(
                workspace_id=self._workspace,
                id=session_id,
                actor_id=self._actor,
                agent_id=agent.agent_id,
                agent_revision=agent.revision,
                title=title,
                state_session_id=state_sid,
                created_at=ts,
                updated_at=ts,
            )
        )
        return PlaygroundSessionView(
            id=session_id,
            workspace_id=self._workspace,
            actor_id=self._actor,
            agent_id=agent.agent_id,
            agent_revision=agent.revision,
            title=title,
            state_session_id=state_sid,
            created_at=ts,
            updated_at=ts,
            turn_count=0,
        )

    async def list_sessions(self, *, limit: int = 50) -> list[PlaygroundSessionView]:
        rows = (
            await self._db.execute(
                select(playground_sessions)
                .where(
                    playground_sessions.c.workspace_id == self._workspace,
                    playground_sessions.c.actor_id == self._actor,
                )
                .order_by(playground_sessions.c.updated_at.desc())
                .limit(max(1, min(limit, 200)))
            )
        ).mappings()
        result: list[PlaygroundSessionView] = []
        for row in rows:
            sid = str(row["id"])
            cnt = int(
                await self._db.scalar(
                    select(func.count())
                    .select_from(playground_turns)
                    .where(
                        playground_turns.c.workspace_id == self._workspace,
                        playground_turns.c.session_id == sid,
                    )
                )
                or 0
            )
            result.append(
                PlaygroundSessionView(
                    id=sid,
                    workspace_id=self._workspace,
                    actor_id=str(row["actor_id"]),
                    agent_id=str(row["agent_id"]),
                    agent_revision=str(row["agent_revision"]),
                    title=str(row["title"]),
                    state_session_id=str(row["state_session_id"]),
                    created_at=int(row["created_at"]),
                    updated_at=int(row["updated_at"]),
                    turn_count=cnt,
                )
            )
        return result

    async def get_session(self, session_id: str) -> PlaygroundSessionView | None:
        row = (
            (
                await self._db.execute(
                    select(playground_sessions).where(
                        playground_sessions.c.workspace_id == self._workspace,
                        playground_sessions.c.actor_id == self._actor,
                        playground_sessions.c.id == session_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        cnt = int(
            await self._db.scalar(
                select(func.count())
                .select_from(playground_turns)
                .where(
                    playground_turns.c.workspace_id == self._workspace,
                    playground_turns.c.session_id == session_id,
                )
            )
            or 0
        )
        return PlaygroundSessionView(
            id=str(row["id"]),
            workspace_id=self._workspace,
            actor_id=str(row["actor_id"]),
            agent_id=str(row["agent_id"]),
            agent_revision=str(row["agent_revision"]),
            title=str(row["title"]),
            state_session_id=str(row["state_session_id"]),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
            turn_count=cnt,
        )

    async def list_turns(self, session_id: str) -> list[PlaygroundTurnView]:
        rows = (
            await self._db.execute(
                select(playground_turns)
                .where(
                    playground_turns.c.workspace_id == self._workspace,
                    playground_turns.c.actor_id == self._actor,
                    playground_turns.c.session_id == session_id,
                )
                .order_by(playground_turns.c.turn_index.asc(), playground_turns.c.created_at.asc())
            )
        ).mappings()
        return [self._row_to_turn(dict(r)) for r in rows]

    async def get_turn_row(self, turn_id: str) -> dict[str, Any] | None:
        row = (
            (
                await self._db.execute(
                    select(playground_turns).where(
                        playground_turns.c.workspace_id == self._workspace,
                        playground_turns.c.actor_id == self._actor,
                        playground_turns.c.id == turn_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row is not None else None

    async def get_detail(self, session_id: str) -> PlaygroundSessionDetail:
        session = await self.get_session(session_id)
        if session is None:
            raise AgentStudioError("not_found", "Playground session not found", 404)
        agent = await AgentRepository(self._db, self._workspace).get(
            session.agent_id, session.agent_revision
        )
        if agent is None:
            raise AgentStudioError("not_found", "Agent revision not found", 404)
        turns = await self.list_turns(session_id)
        state = await MemoryStore(self._db, self._workspace, self._actor).load(
            session.state_session_id
        )
        return PlaygroundSessionDetail(
            session=session,
            agent=agent,
            turns=turns,
            session_state=cast(dict[str, Scalar], dict(state.fields)) if state else {},
            session_state_revision=state.revision if state else 0,
        )

    async def build_report(self, session_id: str) -> PlaygroundReport:
        detail = await self.get_detail(session_id)
        exported_at = await now_ms(self._db)
        total_in = 0
        total_out = 0
        total_nanos = 0
        all_priced = True
        modes: list[str] = []
        sanitized_turns: list[PlaygroundTurnView] = []
        for turn in detail.turns:
            if turn.execution_mode not in modes:
                modes.append(turn.execution_mode)
            total_in += int(turn.input_tokens or 0)
            total_out += int(turn.output_tokens or 0)
            if turn.charged_nanos is None:
                all_priced = False
            else:
                total_nanos += turn.charged_nanos
            sanitized_turns.append(
                turn.model_copy(
                    update={
                        "user_message": redact_secrets(turn.user_message),
                        "assistant_message": (
                            redact_secrets(turn.assistant_message)
                            if turn.assistant_message is not None
                            else None
                        ),
                    }
                )
            )
        final_nanos = total_nanos if all_priced else None
        payload = {
            "report_version": 1,
            "workspace_id": self._workspace,
            "session": detail.session.model_dump(mode="json"),
            "agent_id": detail.agent.agent_id,
            "agent_revision": detail.agent.revision,
            "turns": [t.model_dump(mode="json") for t in sanitized_turns],
            "session_state": detail.session_state,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return PlaygroundReport(
            report_version=1,
            exported_at=exported_at,
            workspace_id=self._workspace,
            sha256=sha,
            session=detail.session,
            agent_id=detail.agent.agent_id,
            agent_revision=detail.agent.revision,
            agent_name=detail.agent.spec.name,
            execution_modes_used=modes,
            total_turns=len(sanitized_turns),
            total_input_tokens=total_in,
            total_output_tokens=total_out,
            total_charged_nanos=final_nanos,
            total_cost_usd=_format_usd(final_nanos),
            session_state=detail.session_state,
            turns=sanitized_turns,
        )


def _offline_demo_structured(
    spec: AgentSpec,
    message: str,
    tool_outputs: dict[str, str],
    memory_hits: list[str],
) -> dict[str, Scalar]:
    assert spec.structured_output is not None
    combined = (
        message + "\n" + "\n".join(tool_outputs.values()) + "\n" + "\n".join(memory_hits)
    ).lower()
    result: dict[str, Scalar] = {}
    for field_name, field_type in spec.structured_output.fields.items():
        if field_type == "boolean":
            token = field_name.replace("_", " ").lower()
            result[field_name] = token in combined or "migration" in combined
        elif field_type == "integer":
            result[field_name] = len(tool_outputs) + len(memory_hits)
        elif field_type == "number":
            result[field_name] = float(len(message))
        else:
            result[field_name] = (
                f"[OFFLINE DEMO] {spec.role}: evaluated {field_name} "
                f"(tools={len(tool_outputs)}, memory={len(memory_hits)})"
            )
    return result


def _offline_demo_text(
    spec: AgentSpec,
    message: str,
    tool_outputs: dict[str, str],
    memory_hits: list[str],
    history_count: int,
    structured: dict[str, Scalar] | None,
) -> str:
    lines = [
        f"[OFFLINE DEMO — deterministic, no LLM inference] Agent: {spec.name} ({spec.role})",
        f"Mode: offline_demo | Routing: {spec.routing_mode} | History turns: {history_count}",
        f"Received task: {message[:280]}",
    ]
    if tool_outputs:
        lines.append("Executed tools (via AgentOS ToolRegistry):")
        for tool_name, content in tool_outputs.items():
            snippet = content.replace("\n", " ")[:180]
            lines.append(f"- {tool_name}: {snippet}")
    if memory_hits:
        lines.append(
            f"Retrieved {len(memory_hits)} private actor memory record(s) "
            "(framed as untrusted data)."
        )
    if structured is not None:
        lines.append("Structured output: " + json.dumps(structured, sort_keys=True))
    else:
        first_line = spec.instructions.strip().splitlines()[0][:180]
        lines.append(f"Applied instructions: {first_line}")
        lines.append(
            "Checklist summary: policy checks passed, bounds enforced "
            f"(max_steps={spec.budget.max_steps}, max_tool_calls={spec.budget.max_tool_calls}, "
            f"max_tokens={spec.budget.max_tokens_per_run})."
        )
    return "\n".join(lines)


class AgentRuntime:
    """Real AgentOS execution engine for Studio agents, Playground, Tools, Memory, and Gateway."""

    def __init__(
        self,
        engine: AsyncEngine,
        registry: ToolRegistry,
        gateway: ModelGateway | None = None,
        qdrant: Qdrant | None = None,
    ) -> None:
        self._engine = engine
        self._registry = registry
        self._gateway = gateway
        self._qdrant = qdrant
        self._cancel_flags: dict[tuple[str, str], asyncio.Event] = {}

    def _is_cancelled(self, workspace_id: str, turn_id: str) -> bool:
        ev = self._cancel_flags.get((workspace_id, turn_id))
        return ev.is_set() if ev is not None else False

    async def execute_tool(
        self,
        *,
        workspace_id: str,
        trace_id: str,
        spec: AgentSpec,
        tool_name: str,
        arguments: dict[str, Scalar] | None = None,
        approved: bool = False,
    ) -> tuple[ToolCallTrace, str | None]:
        """Execute one declared AgentOS tool via ToolRegistry with strict policy & schema checks."""
        call_id = uuid4().hex[:12]
        args = dict(arguments or {})
        t0 = time.perf_counter()
        if tool_name not in spec.tools:
            return (
                ToolCallTrace(
                    call_id=call_id,
                    tool=tool_name,
                    effect="unknown",
                    state="denied",
                    arguments=args,
                    error_code="tool_not_declared",
                ),
                None,
            )
        manifest_entry = self._registry.manifests.get(tool_name)
        if manifest_entry is None:
            return (
                ToolCallTrace(
                    call_id=call_id,
                    tool=tool_name,
                    effect="unknown",
                    state="denied",
                    arguments=args,
                    error_code="tool_denied",
                ),
                None,
            )
        effect = manifest_entry.effect
        if effect == "read" and "read" not in spec.capabilities:
            return (
                ToolCallTrace(
                    call_id=call_id,
                    tool=tool_name,
                    effect=effect,
                    state="denied",
                    arguments=args,
                    error_code="capability_denied",
                ),
                None,
            )
        if effect == "local_marker" and "local_marker" not in spec.capabilities:
            return (
                ToolCallTrace(
                    call_id=call_id,
                    tool=tool_name,
                    effect=effect,
                    state="denied",
                    arguments=args,
                    error_code="capability_denied",
                ),
                None,
            )
        if effect == "workspace_artifact":
            if "workspace_artifact" not in spec.capabilities or not approved:
                return (
                    ToolCallTrace(
                        call_id=call_id,
                        tool=tool_name,
                        effect=effect,
                        state="denied",
                        arguments=args,
                        error_code="approval_required" if not approved else "capability_denied",
                        approval_required=True,
                    ),
                    None,
                )
        pin = spec.tool_revisions.get(tool_name) or (
            BUILTINS[tool_name].digest if tool_name in BUILTINS else ""
        )
        handler = self._registry.resolve(tool_name, pin)
        if handler is None:
            return (
                ToolCallTrace(
                    call_id=call_id,
                    tool=tool_name,
                    effect=effect,
                    state="denied",
                    arguments=args,
                    error_code="tool_denied",
                ),
                None,
            )

        timeout_s = 5 if manifest_entry.mcp is not None else 2
        op_id = canonical_digest([workspace_id, trace_id, tool_name, pin, args])
        output: ToolOutput | None = None
        err_code: str | None = None
        async with self._engine.connect() as db:
            started_ms = await now_ms(db)
        try:
            async with asyncio.timeout(timeout_s):
                raw_out = await handler(ToolInput(), op_id)
                output = ToolOutput.model_validate(raw_out.model_dump())
        except ToolSchemaDriftError:
            err_code = "schema_drift"
        except (TimeoutError, OSError):
            err_code = "tool_disconnected"
        except (ValidationError, ValueError, TypeError):
            err_code = "invalid_tool_output"
        except Exception:
            err_code = "tool_error"
        duration_ms = max(0, int((time.perf_counter() - t0) * 1000))
        async with self._engine.begin() as db:
            ended_ms = await now_ms(db)
            await TraceRepository(db, workspace_id).record_span(
                trace_id=trace_id,
                name=f"agent_tool:{tool_name}",
                kind="tool",
                status="ok" if output is not None else "error",
                started_at=started_ms,
                ended_at=ended_ms,
                attributes={
                    "tool": tool_name,
                    "effect": effect,
                    "error_code": err_code or "",
                },
            )
        if output is None:
            return (
                ToolCallTrace(
                    call_id=call_id,
                    tool=tool_name,
                    effect=effect,
                    state="failed",
                    arguments=args,
                    duration_ms=duration_ms,
                    error_code=err_code or "tool_error",
                ),
                None,
            )
        out_digest = canonical_digest(output.model_dump())
        preview = redact_secrets(output.notes)[:320]
        return (
            ToolCallTrace(
                call_id=call_id,
                tool=tool_name,
                effect=effect,
                state="succeeded",
                arguments=args,
                output_preview=preview,
                output_digest=out_digest,
                duration_ms=duration_ms,
            ),
            output.notes,
        )

    async def execute_standalone(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        agent: AgentRevision,
        message: str,
        request_id: str,
        execution_mode_override: AgentExecutionMode | None = None,
        routing_mode_override: RoutingMode | None = None,
        max_cost_nanos_override: int | None = None,
        force_disallow_paid: bool = False,
        history_lines: list[str] | None = None,
        approved: bool = False,
        memory_query: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> tuple[
        TurnStatus,
        AgentExecutionMode,
        str | None,
        dict[str, Scalar] | None,
        list[ToolCallTrace],
        list[TimelineStep],
        dict[str, Any],
    ]:
        """Core bounded execution helper used by both Playground streaming and Multi-Agent Teams."""
        spec = agent.spec
        exec_mode: AgentExecutionMode = execution_mode_override or spec.execution_mode
        routing_mode: RoutingMode = routing_mode_override or spec.routing_mode
        allow_paid = spec.allow_paid and not force_disallow_paid
        max_cost = (
            max_cost_nanos_override
            if max_cost_nanos_override is not None
            else spec.budget.max_cost_nanos_per_run
        )
        timeline: list[TimelineStep] = []
        tool_traces: list[ToolCallTrace] = []
        meta: dict[str, Any] = {
            "provider": None,
            "model": None,
            "routing_mode": routing_mode,
            "model_request_id": None,
            "input_tokens": None,
            "output_tokens": None,
            "charged_nanos": None,
            "cost_usd": None,
            "error_code": None,
        }
        t_start = time.perf_counter()

        async def _ts() -> int:
            async with self._engine.connect() as db:
                return await now_ms(db)

        def _check_cancel() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        if contains_secret(message):
            ts = await _ts()
            timeline.append(
                TimelineStep(
                    stage="secret_guard",
                    status="error",
                    timestamp_ms=ts,
                    detail="Input rejected because recognizable credentials were detected.",
                )
            )
            meta["error_code"] = "secret_detected"
            return "failed", exec_mode, None, None, tool_traces, timeline, meta

        # Stage 1: Route & privacy preflight when using Model Gateway
        route_cfg = None
        if exec_mode == "model_gateway":
            if self._gateway is None:
                ts = await _ts()
                timeline.append(
                    TimelineStep(
                        stage="gateway_preflight",
                        status="error",
                        timestamp_ms=ts,
                        detail="Model Gateway is disabled (--enable-gateway required).",
                    )
                )
                meta["error_code"] = "gateway_unavailable"
                return "failed", exec_mode, None, None, tool_traces, timeline, meta
            if not spec.model_route or spec.model_route not in self._gateway.config.routes:
                ts = await _ts()
                timeline.append(
                    TimelineStep(
                        stage="gateway_preflight",
                        status="error",
                        timestamp_ms=ts,
                        detail=f"Model route '{spec.model_route}' is not configured.",
                    )
                )
                meta["error_code"] = "route_denied"
                return "failed", exec_mode, None, None, tool_traces, timeline, meta
            route_cfg = self._gateway.config.routes[spec.model_route]
            if spec.memory.enabled and route_cfg.classification != "local":
                ts = await _ts()
                timeline.append(
                    TimelineStep(
                        stage="privacy_guard",
                        status="error",
                        timestamp_ms=ts,
                        detail="Blocked private actor memory egress to a public model route.",
                    )
                )
                meta["error_code"] = "model_egress_denied"
                return "failed", exec_mode, None, None, tool_traces, timeline, meta

        # Stage 2: Human approval check
        needs_approval = (
            spec.approval.require_approval
            or any(t in spec.approval.approval_tools for t in spec.tools)
            or "publish_report" in spec.tools
        )
        if needs_approval and not approved:
            ts = await _ts()
            timeline.append(
                TimelineStep(
                    stage="approval_gate",
                    status="waiting",
                    timestamp_ms=ts,
                    detail="Waiting for human reviewer approval before tool/model execution.",
                )
            )
            for tool in spec.tools:
                if tool in spec.approval.approval_tools or tool == "publish_report":
                    tool_traces.append(
                        ToolCallTrace(
                            call_id=uuid4().hex[:12],
                            tool=tool,
                            effect=(
                                self._registry.manifests[tool].effect
                                if tool in self._registry.manifests
                                else "workspace_artifact"
                            ),
                            state="waiting_approval",
                            approval_required=True,
                        )
                    )
            return "waiting_approval", exec_mode, None, None, tool_traces, timeline, meta

        # Stage 3: Private Memory Retrieval (actor-scoped)
        memory_records: list[dict[str, str]] = []
        if spec.memory.enabled:
            q_text = memory_query or spec.memory.default_query or message[:120]
            if any(ch.isalnum() for ch in q_text):
                t_mem = time.perf_counter()
                mem_res = await retrieve(
                    self._engine,
                    workspace_id,
                    actor_id,
                    MemoryQuery(
                        query=q_text[:256],
                        mode=spec.memory.mode,
                        limit=spec.memory.max_results,
                    ),
                    self._qdrant,
                )
                memory_records = [
                    {"source": item.source, "content": item.content} for item in mem_res.items
                ]
                mem_ms = max(0, int((time.perf_counter() - t_mem) * 1000))
                ts = await _ts()
                timeline.append(
                    TimelineStep(
                        stage="memory_retrieve",
                        status="ok",
                        timestamp_ms=ts,
                        duration_ms=mem_ms,
                        detail=(
                            f"Retrieved {len(memory_records)} private memory record(s) "
                            f"({mem_res.mode})."
                        ),
                    )
                )

        if _check_cancel():
            ts = await _ts()
            timeline.append(
                TimelineStep(
                    stage="cancelled",
                    status="cancelled",
                    timestamp_ms=ts,
                    detail="Turn cancelled before tool execution.",
                )
            )
            return "cancelled", exec_mode, None, None, tool_traces, timeline, meta

        # Stage 4: Declared Tool Execution (bounded by max_tool_calls)
        tool_outputs: dict[str, str] = {}
        tools_used = 0
        for tool_name in spec.tools:
            if _check_cancel():
                ts = await _ts()
                timeline.append(
                    TimelineStep(
                        stage="cancelled",
                        status="cancelled",
                        timestamp_ms=ts,
                        detail="Turn cancelled during tool execution.",
                    )
                )
                return "cancelled", exec_mode, None, None, tool_traces, timeline, meta
            if tools_used >= spec.budget.max_tool_calls:
                ts = await _ts()
                timeline.append(
                    TimelineStep(
                        stage="tool_budget",
                        status="warn",
                        timestamp_ms=ts,
                        detail=f"Reached max_tool_calls ({spec.budget.max_tool_calls}).",
                    )
                )
                break
            trace_item, out_text = await self.execute_tool(
                workspace_id=workspace_id,
                trace_id=request_id,
                spec=spec,
                tool_name=tool_name,
                approved=approved,
            )
            tool_traces.append(trace_item)
            tools_used += 1
            ts = await _ts()
            timeline.append(
                TimelineStep(
                    stage=f"tool:{tool_name}",
                    status="ok" if trace_item.state == "succeeded" else "error",
                    timestamp_ms=ts,
                    duration_ms=trace_item.duration_ms,
                    detail=(
                        f"Executed {tool_name} ({trace_item.effect})"
                        if trace_item.state == "succeeded"
                        else f"Tool {tool_name} failed: {trace_item.error_code}"
                    ),
                )
            )
            if trace_item.state != "succeeded":
                meta["error_code"] = trace_item.error_code or "tool_denied"
                return "failed", exec_mode, None, None, tool_traces, timeline, meta
            if out_text is not None:
                tool_outputs[tool_name] = out_text

        # Prompt-injection telemetry check across untrusted memory + tool outputs
        untrusted_records = list(memory_records) + [
            {"source": f"tool:{k}", "content": v} for k, v in tool_outputs.items()
        ]
        signals: list[str] = []
        for rec in untrusted_records:
            signals.extend(detect_prompt_injection(rec["content"]))
        unique_signals = sorted(set(signals))
        if unique_signals:
            ts = await _ts()
            async with self._engine.begin() as db:
                await TraceRepository(db, workspace_id).record_span(
                    trace_id=request_id,
                    name="guard:prompt_injection_detected",
                    kind="model",
                    status="error",
                    started_at=ts,
                    ended_at=ts,
                    attributes={"signals": ",".join(unique_signals), "count": len(unique_signals)},
                )
            timeline.append(
                TimelineStep(
                    stage="injection_guard",
                    status="warn",
                    timestamp_ms=ts,
                    detail=(
                        f"Detected {len(unique_signals)} untrusted prompt-injection signal(s); "
                        "framed as data."
                    ),
                )
            )

        # Stage 5: Execution (offline_demo vs real ModelGateway)
        if exec_mode == "offline_demo":
            t_demo = time.perf_counter()
            structured = (
                _offline_demo_structured(
                    spec, message, tool_outputs, [r["content"] for r in memory_records]
                )
                if spec.structured_output is not None
                else None
            )
            reply = _offline_demo_text(
                spec,
                message,
                tool_outputs,
                [r["content"] for r in memory_records],
                len(history_lines or []),
                structured,
            )
            demo_ms = max(0, int((time.perf_counter() - t_demo) * 1000))
            ts = await _ts()
            timeline.append(
                TimelineStep(
                    stage="offline_demo",
                    status="ok",
                    timestamp_ms=ts,
                    duration_ms=demo_ms,
                    detail="Completed deterministic offline demo (0 model tokens, $0.00).",
                )
            )
            meta.update(
                provider="offline-demo",
                model="deterministic-runtime-check",
                routing_mode=routing_mode,
                input_tokens=0,
                output_tokens=0,
                charged_nanos=0,
                cost_usd="0.00",
            )
            return "succeeded", exec_mode, reply, structured, tool_traces, timeline, meta

        # Real ModelGateway execution
        assert self._gateway is not None and route_cfg is not None and spec.model_route is not None
        system_prompt = f"Role: {spec.role}\n\nInstructions:\n{spec.instructions}"
        prompt_parts: list[str] = []
        if history_lines:
            prompt_parts.append("Recent conversation:\n" + "\n".join(history_lines[-8:]))
        prompt_parts.append(f"User task:\n{message}")
        base_prompt = "\n\n".join(prompt_parts)
        if untrusted_records:
            envelope, _ = frame_untrusted_memory(base_prompt, untrusted_records)
            final_prompt = json.dumps(envelope, ensure_ascii=False)
        else:
            final_prompt = base_prompt
        if len(final_prompt) > 16384:
            final_prompt = final_prompt[:16384]

        # Expose tool specs for model-driven tool calling (only when no structured_output)
        model_tools: tuple[ToolSpec, ...] = ()
        if spec.structured_output is None and "tool_calling" in spec.capabilities and spec.tools:
            model_tools = tuple(
                ToolSpec(
                    name=tool_name,
                    description=f"AgentOS authorized tool '{tool_name}'",
                    parameters=ObjectSpec(fields={}),
                )
                for tool_name in spec.tools[:4]
                if tool_name in self._registry.manifests
            )

        effective_max_out = min(spec.max_output_tokens, spec.budget.max_tokens_per_run)
        model_req = ModelRequest(
            route=spec.model_route,
            classification=route_cfg.classification,
            prompt=final_prompt,
            system_prompt=system_prompt[:8192],
            temperature=spec.temperature,
            max_context_tokens=spec.max_context_tokens,
            provider_override=spec.provider_override,
            max_output_tokens=max(16, effective_max_out),
            tools=model_tools,
            output=spec.structured_output,
            routing_mode=routing_mode,
            max_cost_nanos=max_cost,
        )

        # Fail-closed paid authorization check using dry-run explain BEFORE any dispatch
        try:
            explanation = self._gateway.explain(model_req, streaming=False)
        except ProviderError as exc:
            ts = await _ts()
            timeline.append(
                TimelineStep(
                    stage="routing_preflight",
                    status="error",
                    timestamp_ms=ts,
                    detail=f"Gateway routing preflight rejected: {exc.code}",
                )
            )
            meta["error_code"] = f"model_{exc.code}"
            return "failed", exec_mode, None, None, tool_traces, timeline, meta

        if explanation.selected_provider is None:
            ts = await _ts()
            timeline.append(
                TimelineStep(
                    stage="routing_preflight",
                    status="error",
                    timestamp_ms=ts,
                    detail=explanation.summary,
                )
            )
            # Determine specific error reason from decisions
            reason = explanation.decisions[0].reason if explanation.decisions else "route_denied"
            meta["error_code"] = f"model_{reason}"
            return "failed", exec_mode, None, None, tool_traces, timeline, meta

        selected_prov = self._gateway.config.providers[explanation.selected_provider]
        if not selected_prov.is_free and not allow_paid:
            ts = await _ts()
            timeline.append(
                TimelineStep(
                    stage="paid_guard",
                    status="error",
                    timestamp_ms=ts,
                    detail=(
                        f"Candidate '{explanation.selected_provider}' ({selected_prov.model}) "
                        "is not verified free/local and allow_paid=false."
                    ),
                )
            )
            meta["error_code"] = "paid_authorization_required"
            return "failed", exec_mode, None, None, tool_traces, timeline, meta

        # Execute bounded agent loop (up to spec.budget.max_steps)
        total_in = 0
        total_out = 0
        total_nanos = 0
        all_priced = True
        final_text = ""
        final_structured: dict[str, Scalar] | None = None
        last_provider: str | None = None
        last_model: str | None = None
        last_req_id: str | None = None
        current_req = model_req

        for step_idx in range(1, spec.budget.max_steps + 1):
            if _check_cancel():
                ts = await _ts()
                timeline.append(
                    TimelineStep(
                        stage="cancelled",
                        status="cancelled",
                        timestamp_ms=ts,
                        detail=f"Cancelled before model step {step_idx}.",
                    )
                )
                return (
                    "cancelled",
                    exec_mode,
                    final_text or None,
                    final_structured,
                    tool_traces,
                    timeline,
                    meta,
                )

            step_req_id = uuid4().hex
            last_req_id = step_req_id
            t_step = time.perf_counter()
            ts_start = await _ts()
            try:
                async with asyncio.timeout(spec.budget.timeout_seconds):
                    result = await self._gateway.generate(workspace_id, current_req, step_req_id)
            except TimeoutError:
                ts = await _ts()
                timeline.append(
                    TimelineStep(
                        stage=f"model_step_{step_idx}",
                        status="error",
                        timestamp_ms=ts,
                        duration_ms=max(0, int((time.perf_counter() - t_step) * 1000)),
                        detail="Model step exceeded timeout_seconds.",
                    )
                )
                meta["error_code"] = "step_timeout"
                return "failed", exec_mode, None, None, tool_traces, timeline, meta
            except ProviderError as exc:
                ts = await _ts()
                timeline.append(
                    TimelineStep(
                        stage=f"model_step_{step_idx}",
                        status="error",
                        timestamp_ms=ts,
                        duration_ms=max(0, int((time.perf_counter() - t_step) * 1000)),
                        detail=f"Model Gateway error: {exc.code}",
                    )
                )
                meta["error_code"] = f"model_{exc.code}"
                return "failed", exec_mode, None, None, tool_traces, timeline, meta

            step_ms = max(0, int((time.perf_counter() - t_step) * 1000))
            ts_end = await _ts()
            last_provider = result.provider
            last_model = result.model
            final_text = result.text
            final_structured = result.structured

            # Read authoritative SQL ledger cost & tokens
            usage_rows = await inspect_usage(self._engine, workspace_id, step_req_id)
            step_in = int(result.usage.input_tokens or 0)
            step_out = int(result.usage.output_tokens or 0)
            total_in += step_in
            total_out += step_out
            step_nanos: int | None = 0
            for ur in usage_rows:
                if ur.charged_nanos is None:
                    step_nanos = None
                    break
                step_nanos = (step_nanos or 0) + ur.charged_nanos
            if step_nanos is None:
                all_priced = False
            else:
                total_nanos += step_nanos

            async with self._engine.begin() as db:
                await TraceRepository(db, workspace_id).record_span(
                    trace_id=request_id,
                    name=f"agent_model:{result.provider}",
                    kind="model",
                    status="ok",
                    started_at=ts_start,
                    ended_at=ts_end,
                    attributes={
                        "provider": result.provider,
                        "model": result.model,
                        "step": step_idx,
                        "input_tokens": step_in,
                        "output_tokens": step_out,
                    },
                )
            timeline.append(
                TimelineStep(
                    stage=f"model_step_{step_idx}",
                    status="ok",
                    timestamp_ms=ts_end,
                    duration_ms=step_ms,
                    detail=(
                        f"{result.provider} ({result.model}): {step_in} in / {step_out} out tokens"
                    ),
                )
            )

            # Enforce agent token budget
            if total_in + total_out > spec.budget.max_tokens_per_run and result.tools:
                meta["error_code"] = "agent_budget_exhausted"
                meta.update(
                    provider=last_provider,
                    model=last_model,
                    model_request_id=last_req_id,
                    input_tokens=total_in,
                    output_tokens=total_out,
                    charged_nanos=total_nanos if all_priced else None,
                    cost_usd=_format_usd(total_nanos if all_priced else None),
                )
                return (
                    "failed",
                    exec_mode,
                    final_text or None,
                    final_structured,
                    tool_traces,
                    timeline,
                    meta,
                )

            # Handle model-proposed tool calls if present
            if not result.tools:
                break
            if step_idx >= spec.budget.max_steps:
                timeline.append(
                    TimelineStep(
                        stage="step_bound",
                        status="warn",
                        timestamp_ms=ts_end,
                        detail=f"Stopped tool loop at max_steps={spec.budget.max_steps}.",
                    )
                )
                break
            exchanges: list[ToolExchange] = []
            for proposal in result.tools:
                if tools_used >= spec.budget.max_tool_calls:
                    meta["error_code"] = "agent_budget_exhausted"
                    return (
                        "failed",
                        exec_mode,
                        final_text or None,
                        final_structured,
                        tool_traces,
                        timeline,
                        meta,
                    )
                t_trace, t_text = await self.execute_tool(
                    workspace_id=workspace_id,
                    trace_id=request_id,
                    spec=spec,
                    tool_name=proposal.name,
                    arguments=proposal.arguments,
                    approved=approved,
                )
                tool_traces.append(t_trace)
                tools_used += 1
                if t_trace.state != "succeeded":
                    meta["error_code"] = t_trace.error_code or "tool_denied"
                    return (
                        "failed",
                        exec_mode,
                        final_text or None,
                        final_structured,
                        tool_traces,
                        timeline,
                        meta,
                    )
                exchanges.append(ToolExchange(call=proposal, output=(t_text or "")[:8192]))
            current_req = current_req.model_copy(
                update={
                    "continuation": Continuation(
                        provider=result.provider, exchanges=tuple(exchanges)
                    )
                }
            )

        final_nanos = total_nanos if all_priced else None
        meta.update(
            provider=last_provider,
            model=last_model,
            routing_mode=routing_mode,
            model_request_id=last_req_id,
            input_tokens=total_in,
            output_tokens=total_out,
            charged_nanos=final_nanos,
            cost_usd=_format_usd(final_nanos),
            elapsed_ms=max(0, int((time.perf_counter() - t_start) * 1000)),
        )
        return (
            "succeeded",
            exec_mode,
            final_text,
            final_structured,
            tool_traces,
            timeline,
            meta,
        )

    async def _update_session_state(
        self,
        workspace_id: str,
        actor_id: str,
        state_session_id: str,
        agent_name: str,
        turn_index: int,
        summary_text: str,
    ) -> None:
        safe_summary = redact_secrets(summary_text).replace("\n", " ")[:240]
        if contains_secret(safe_summary):
            return
        for _ in range(3):
            try:
                async with self._engine.begin() as db:
                    store = MemoryStore(db, workspace_id, actor_id)
                    current = await store.load(state_session_id)
                    expected = current.revision if current is not None else 0
                    await store.apply(
                        state_session_id,
                        StatePatch(
                            expected_revision=expected,
                            changes={
                                "topic": agent_name[:64],
                                "summary": safe_summary,
                                "cursor": f"turn-{turn_index}",
                            },
                            merge_disjoint=expected > 0,
                        ),
                    )
                return
            except Conflict:
                continue

    async def run_playground_turn_stream(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        session_id: str,
        request: PlaygroundTurnRequest,
        request_id: str,
        parent_turn_id: str | None = None,
        resume_turn_id: str | None = None,
        approved: bool = False,
    ) -> AsyncGenerator[PlaygroundStreamEvent, None]:
        """Run a Playground turn with real streaming SSE events and durable SQL persistence."""
        async with self._engine.connect() as db:
            pg_repo = PlaygroundRepository(db, workspace_id, actor_id)
            detail = await pg_repo.get_detail(session_id)
            ts = await now_ms(db)

        agent = detail.agent
        spec = agent.spec
        exec_mode: AgentExecutionMode = request.execution_mode_override or spec.execution_mode
        routing_mode: RoutingMode = request.routing_mode_override or spec.routing_mode

        if resume_turn_id is not None:
            turn_id = resume_turn_id
            existing_turn = next((t for t in detail.turns if t.id == resume_turn_id), None)
            if existing_turn is None:
                raise AgentStudioError("not_found", "Turn not found", 404)
            turn_index = existing_turn.turn_index
        else:
            turn_id = uuid4().hex
            turn_index = (detail.turns[-1].turn_index + 1) if detail.turns else 1
            pending_opts = request.model_dump(mode="json")
            async with self._engine.begin() as db:
                await db.execute(
                    playground_turns.insert().values(
                        workspace_id=workspace_id,
                        id=turn_id,
                        session_id=session_id,
                        turn_index=turn_index,
                        actor_id=actor_id,
                        agent_id=agent.agent_id,
                        agent_revision=agent.revision,
                        status="running",
                        execution_mode=exec_mode,
                        user_message=request.message,
                        assistant_message=None,
                        structured_output=None,
                        tool_calls=[],
                        timeline=[],
                        diagnosis=None,
                        routing_mode=routing_mode,
                        parent_turn_id=parent_turn_id,
                        pending_options=pending_opts,
                        created_at=ts,
                        finished_at=None,
                    )
                )
                await db.execute(
                    playground_sessions.update()
                    .where(
                        playground_sessions.c.workspace_id == workspace_id,
                        playground_sessions.c.id == session_id,
                    )
                    .values(updated_at=ts)
                )

        cancel_ev = asyncio.Event()
        self._cancel_flags[(workspace_id, turn_id)] = cancel_ev
        t0 = time.perf_counter()

        try:
            yield PlaygroundStreamEvent(
                type="status",
                turn_id=turn_id,
                status="running",
                detail=f"Running {spec.name} ({exec_mode})",
            )

            history_lines: list[str] = []
            for prev in detail.turns[-6:]:
                if prev.id == turn_id or prev.status != "succeeded":
                    continue
                history_lines.append(f"User: {prev.user_message[:400]}")
                if prev.assistant_message:
                    history_lines.append(f"Assistant: {prev.assistant_message[:400]}")

            # Stream live from ModelGateway when single-step text without tools or schema
            use_live_gateway_stream = (
                exec_mode == "model_gateway"
                and self._gateway is not None
                and spec.model_route is not None
                and spec.model_route in self._gateway.config.routes
                and spec.structured_output is None
                and not spec.tools
                and not (spec.approval.require_approval and not approved)
                and not (
                    spec.memory.enabled
                    and self._gateway.config.routes[spec.model_route].classification != "local"
                )
                and not contains_secret(request.message)
            )

            if use_live_gateway_stream:
                assert self._gateway is not None and spec.model_route is not None
                route_cfg = self._gateway.config.routes[spec.model_route]
                timeline: list[TimelineStep] = []
                tool_traces: list[ToolCallTrace] = []
                memory_records: list[dict[str, str]] = []
                if spec.memory.enabled:
                    q_text = (
                        request.memory_query or spec.memory.default_query or request.message[:120]
                    )
                    if any(ch.isalnum() for ch in q_text):
                        t_m = time.perf_counter()
                        mem_res = await retrieve(
                            self._engine,
                            workspace_id,
                            actor_id,
                            MemoryQuery(
                                query=q_text[:256],
                                mode=spec.memory.mode,
                                limit=spec.memory.max_results,
                            ),
                            self._qdrant,
                        )
                        memory_records = [
                            {"source": it.source, "content": it.content} for it in mem_res.items
                        ]
                        async with self._engine.connect() as db:
                            m_ts = await now_ms(db)
                        step = TimelineStep(
                            stage="memory_retrieve",
                            status="ok",
                            timestamp_ms=m_ts,
                            duration_ms=max(0, int((time.perf_counter() - t_m) * 1000)),
                            detail=f"Retrieved {len(memory_records)} private memory record(s).",
                        )
                        timeline.append(step)
                        yield PlaygroundStreamEvent(type="timeline", turn_id=turn_id, step=step)

                system_prompt = f"Role: {spec.role}\n\nInstructions:\n{spec.instructions}"
                parts = []
                if history_lines:
                    parts.append("Recent conversation:\n" + "\n".join(history_lines))
                parts.append(f"User task:\n{request.message}")
                base_prompt = "\n\n".join(parts)
                if memory_records:
                    env, sigs = frame_untrusted_memory(base_prompt, memory_records)
                    final_prompt = json.dumps(env, ensure_ascii=False)[:16384]
                    if sigs:
                        async with self._engine.begin() as db:
                            g_ts = await now_ms(db)
                            await TraceRepository(db, workspace_id).record_span(
                                trace_id=request_id,
                                name="guard:prompt_injection_detected",
                                kind="model",
                                status="error",
                                started_at=g_ts,
                                ended_at=g_ts,
                                attributes={"signals": ",".join(sigs), "count": len(sigs)},
                            )
                else:
                    final_prompt = base_prompt[:16384]

                max_cost = (
                    request.max_cost_nanos_override
                    if request.max_cost_nanos_override is not None
                    else spec.budget.max_cost_nanos_per_run
                )
                model_req = ModelRequest(
                    route=spec.model_route,
                    classification=route_cfg.classification,
                    prompt=final_prompt,
                    system_prompt=system_prompt[:8192],
                    temperature=spec.temperature,
                    max_context_tokens=spec.max_context_tokens,
                    provider_override=spec.provider_override,
                    max_output_tokens=max(
                        16, min(spec.max_output_tokens, spec.budget.max_tokens_per_run)
                    ),
                    routing_mode=routing_mode,
                    max_cost_nanos=max_cost,
                )
                # Check streaming support & paid authorization via dry-run explain
                stream_explain = self._gateway.explain(model_req, streaming=True)
                do_stream = stream_explain.selected_provider is not None
                check_explain = (
                    stream_explain
                    if do_stream
                    else self._gateway.explain(model_req, streaming=False)
                )
                if check_explain.selected_provider is None:
                    reason = (
                        check_explain.decisions[0].reason
                        if check_explain.decisions
                        else "route_denied"
                    )
                    status: TurnStatus = "failed"
                    reply: str | None = None
                    structured: dict[str, Scalar] | None = None
                    meta: dict[str, Any] = {
                        "error_code": f"model_{reason}",
                        "routing_mode": routing_mode,
                    }
                else:
                    sel_prov = self._gateway.config.providers[check_explain.selected_provider]
                    if not sel_prov.is_free and not spec.allow_paid:
                        status = "failed"
                        reply = None
                        structured = None
                        meta = {
                            "error_code": "paid_authorization_required",
                            "routing_mode": routing_mode,
                        }
                    else:
                        chunks: list[str] = []
                        model_result = None
                        err_code: str | None = None
                        t_m0 = time.perf_counter()
                        async with self._engine.connect() as db:
                            m_start = await now_ms(db)
                        try:
                            async with asyncio.timeout(spec.budget.timeout_seconds):
                                async with aclosing(
                                    self._gateway.stream(
                                        workspace_id,
                                        model_req,
                                        request_id,
                                        streaming=do_stream,
                                    )
                                ) as events:
                                    async for ev in events:
                                        if cancel_ev.is_set():
                                            err_code = "cancelled"
                                            break
                                        if ev.type == "delta" and ev.text:
                                            chunks.append(ev.text)
                                            yield PlaygroundStreamEvent(
                                                type="delta", turn_id=turn_id, text=ev.text
                                            )
                                        elif ev.type == "completed" and ev.result is not None:
                                            model_result = ev.result
                                            if not chunks and ev.result.text:
                                                chunks.append(ev.result.text)
                                                yield PlaygroundStreamEvent(
                                                    type="delta",
                                                    turn_id=turn_id,
                                                    text=ev.result.text,
                                                )
                        except TimeoutError:
                            err_code = "step_timeout"
                        except ProviderError as exc:
                            err_code = f"model_{exc.code}"

                        m_ms = max(0, int((time.perf_counter() - t_m0) * 1000))
                        async with self._engine.connect() as db:
                            m_end = await now_ms(db)

                        if err_code == "cancelled":
                            status = "cancelled"
                            reply = "".join(chunks) or None
                            structured = None
                            meta = {"error_code": None, "routing_mode": routing_mode}
                        elif err_code is not None or model_result is None:
                            status = "failed"
                            reply = "".join(chunks) or None
                            structured = None
                            meta = {
                                "error_code": err_code or "model_empty_response",
                                "routing_mode": routing_mode,
                            }
                            step = TimelineStep(
                                stage="model_stream",
                                status="error",
                                timestamp_ms=m_end,
                                duration_ms=m_ms,
                                detail=f"Model stream failed: {meta['error_code']}",
                            )
                            timeline.append(step)
                            yield PlaygroundStreamEvent(type="timeline", turn_id=turn_id, step=step)
                        else:
                            status = "succeeded"
                            reply = model_result.text
                            structured = model_result.structured
                            usage_rows = await inspect_usage(self._engine, workspace_id, request_id)
                            charged_nanos: int | None = 0
                            for ur in usage_rows:
                                if ur.charged_nanos is None:
                                    charged_nanos = None
                                    break
                                charged_nanos = (charged_nanos or 0) + ur.charged_nanos
                            meta = {
                                "provider": model_result.provider,
                                "model": model_result.model,
                                "routing_mode": routing_mode,
                                "model_request_id": request_id,
                                "input_tokens": model_result.usage.input_tokens,
                                "output_tokens": model_result.usage.output_tokens,
                                "charged_nanos": charged_nanos,
                                "cost_usd": model_result.usage.cost_usd
                                or _format_usd(charged_nanos),
                                "error_code": None,
                            }
                            async with self._engine.begin() as db:
                                await TraceRepository(db, workspace_id).record_span(
                                    trace_id=request_id,
                                    name=f"playground_model:{model_result.provider}",
                                    kind="model",
                                    status="ok",
                                    started_at=m_start,
                                    ended_at=m_end,
                                    attributes={
                                        "provider": model_result.provider,
                                        "model": model_result.model,
                                        "input_tokens": int(model_result.usage.input_tokens or 0),
                                        "output_tokens": int(model_result.usage.output_tokens or 0),
                                    },
                                )
                            step = TimelineStep(
                                stage="model_stream",
                                status="ok",
                                timestamp_ms=m_end,
                                duration_ms=m_ms,
                                detail=(
                                    f"Streamed from {model_result.provider} ({model_result.model})"
                                ),
                            )
                            timeline.append(step)
                            yield PlaygroundStreamEvent(type="timeline", turn_id=turn_id, step=step)
            else:
                (
                    status,
                    exec_mode,
                    reply,
                    structured,
                    tool_traces,
                    timeline,
                    meta,
                ) = await self.execute_standalone(
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    agent=agent,
                    message=request.message,
                    request_id=request_id,
                    execution_mode_override=request.execution_mode_override,
                    routing_mode_override=request.routing_mode_override,
                    max_cost_nanos_override=request.max_cost_nanos_override,
                    history_lines=history_lines,
                    approved=approved,
                    memory_query=request.memory_query,
                    cancel_event=cancel_ev,
                )
                for step in timeline:
                    yield PlaygroundStreamEvent(type="timeline", turn_id=turn_id, step=step)
                for tc in tool_traces:
                    yield PlaygroundStreamEvent(type="tool_call", turn_id=turn_id, tool_call=tc)
                if status == "succeeded" and reply:
                    # Emit deterministic streaming slices so Playground streaming UI works uniformly
                    for line in reply.splitlines(keepends=True):
                        if cancel_ev.is_set():
                            status = "cancelled"
                            break
                        yield PlaygroundStreamEvent(type="delta", turn_id=turn_id, text=line)

            elapsed_ms = max(0, int((time.perf_counter() - t0) * 1000))
            diagnosis = _diagnose_turn(status, meta.get("error_code"), exec_mode)
            async with self._engine.connect() as db:
                finished_ts = await now_ms(db)

            if status == "succeeded" and reply:
                await self._update_session_state(
                    workspace_id,
                    actor_id,
                    detail.session.state_session_id,
                    spec.name,
                    turn_index,
                    reply,
                )
                if (
                    spec.memory.auto_save_summary
                    and "memory_write" in spec.capabilities
                    and not contains_secret(reply)
                ):
                    async with self._engine.begin() as db:
                        await MemoryStore(db, workspace_id, actor_id).create(
                            MemoryWrite(
                                content=f"[{spec.name}] {reply[:600]}",
                                source=f"agent-{agent.agent_id[:40]}",
                                indexable=False,
                            )
                        )

            async with self._engine.begin() as db:
                await db.execute(
                    playground_turns.update()
                    .where(
                        playground_turns.c.workspace_id == workspace_id,
                        playground_turns.c.id == turn_id,
                    )
                    .values(
                        status=status,
                        execution_mode=exec_mode,
                        assistant_message=reply,
                        structured_output=structured,
                        tool_calls=[t.model_dump(mode="json") for t in tool_traces],
                        timeline=[s.model_dump(mode="json") for s in timeline],
                        diagnosis=diagnosis.model_dump(mode="json"),
                        provider=meta.get("provider"),
                        model=meta.get("model"),
                        routing_mode=meta.get("routing_mode"),
                        model_request_id=meta.get("model_request_id"),
                        input_tokens=meta.get("input_tokens"),
                        output_tokens=meta.get("output_tokens"),
                        charged_nanos=meta.get("charged_nanos"),
                        cost_usd=meta.get("cost_usd"),
                        elapsed_ms=elapsed_ms,
                        error_code=meta.get("error_code"),
                        finished_at=finished_ts if status != "waiting_approval" else None,
                    )
                )
                await db.execute(
                    playground_sessions.update()
                    .where(
                        playground_sessions.c.workspace_id == workspace_id,
                        playground_sessions.c.id == session_id,
                    )
                    .values(updated_at=finished_ts)
                )
                row = await PlaygroundRepository(db, workspace_id, actor_id).get_turn_row(turn_id)

            assert row is not None
            turn_view = PlaygroundRepository._row_to_turn(row)
            if status == "waiting_approval":
                yield PlaygroundStreamEvent(
                    type="approval_required",
                    turn_id=turn_id,
                    status="waiting_approval",
                    turn=turn_view,
                    detail="Human approval required before execution proceeds.",
                )
            elif status == "failed":
                yield PlaygroundStreamEvent(
                    type="error",
                    turn_id=turn_id,
                    status="failed",
                    code=turn_view.error_code or "execution_error",
                    turn=turn_view,
                    detail=diagnosis.summary,
                )
            else:
                yield PlaygroundStreamEvent(
                    type="completed",
                    turn_id=turn_id,
                    status=status,
                    turn=turn_view,
                )
        finally:
            self._cancel_flags.pop((workspace_id, turn_id), None)

    async def run_playground_turn(
        self,
        *,
        workspace_id: str,
        actor_id: str,
        session_id: str,
        request: PlaygroundTurnRequest,
        request_id: str,
        parent_turn_id: str | None = None,
        resume_turn_id: str | None = None,
        approved: bool = False,
    ) -> PlaygroundTurnView:
        last_turn: PlaygroundTurnView | None = None
        async with aclosing(
            self.run_playground_turn_stream(
                workspace_id=workspace_id,
                actor_id=actor_id,
                session_id=session_id,
                request=request,
                request_id=request_id,
                parent_turn_id=parent_turn_id,
                resume_turn_id=resume_turn_id,
                approved=approved,
            )
        ) as stream:
            async for ev in stream:
                if ev.turn is not None:
                    last_turn = ev.turn
        if last_turn is None:
            raise AgentStudioError("execution_error", "Playground turn produced no result", 500)
        return last_turn

    async def cancel_turn(
        self, workspace_id: str, actor_id: str, turn_id: str
    ) -> PlaygroundTurnView:
        ev = self._cancel_flags.get((workspace_id, turn_id))
        if ev is not None:
            ev.set()
        async with self._engine.begin() as db:
            repo = PlaygroundRepository(db, workspace_id, actor_id)
            row = await repo.get_turn_row(turn_id)
            if row is None:
                raise AgentStudioError("not_found", "Playground turn not found", 404)
            if row["status"] in {"succeeded", "failed", "cancelled"}:
                raise AgentStudioError(
                    "turn_terminal", "Turn already reached a terminal status", 409
                )
            ts = await now_ms(db)
            diag = _diagnose_turn(
                "cancelled", None, cast(AgentExecutionMode, row["execution_mode"])
            )
            timeline = list(row["timeline"] or [])
            timeline.append(
                TimelineStep(
                    stage="cancelled",
                    status="cancelled",
                    timestamp_ms=ts,
                    detail="Cancelled by operator.",
                ).model_dump(mode="json")
            )
            await db.execute(
                playground_turns.update()
                .where(
                    playground_turns.c.workspace_id == workspace_id,
                    playground_turns.c.id == turn_id,
                )
                .values(
                    status="cancelled",
                    timeline=timeline,
                    diagnosis=diag.model_dump(mode="json"),
                    finished_at=ts,
                )
            )
            updated = await repo.get_turn_row(turn_id)
            assert updated is not None
            return PlaygroundRepository._row_to_turn(updated)

    async def decide_turn_approval(
        self,
        workspace_id: str,
        actor_id: str,
        turn_id: str,
        decision: PlaygroundApprovalRequest,
        request_id: str,
    ) -> PlaygroundTurnView:
        async with self._engine.begin() as db:
            repo = PlaygroundRepository(db, workspace_id, actor_id)
            row = await repo.get_turn_row(turn_id)
            if row is None:
                raise AgentStudioError("not_found", "Playground turn not found", 404)
            if row["status"] != "waiting_approval":
                raise AgentStudioError(
                    "approval_not_pending", "Turn is not waiting for approval", 409
                )
            ts = await now_ms(db)
            await db.execute(
                audit_records.insert().values(
                    workspace_id=workspace_id,
                    id=uuid4().hex,
                    actor_id=actor_id,
                    action=f"playground.approval.{decision.decision}",
                    resource_id=turn_id,
                    revision=str(row["agent_revision"]),
                    timestamp=str(ts),
                )
            )
            if decision.decision == "deny":
                diag = _diagnose_turn(
                    "failed", "approval_denied", cast(AgentExecutionMode, row["execution_mode"])
                )
                timeline = list(row["timeline"] or [])
                timeline.append(
                    TimelineStep(
                        stage="approval_denied",
                        status="error",
                        timestamp_ms=ts,
                        detail=redact_secrets(decision.reason or "Denied by human reviewer."),
                    ).model_dump(mode="json")
                )
                await db.execute(
                    playground_turns.update()
                    .where(
                        playground_turns.c.workspace_id == workspace_id,
                        playground_turns.c.id == turn_id,
                    )
                    .values(
                        status="failed",
                        error_code="approval_denied",
                        timeline=timeline,
                        diagnosis=diag.model_dump(mode="json"),
                        finished_at=ts,
                    )
                )
                updated = await repo.get_turn_row(turn_id)
                assert updated is not None
                return PlaygroundRepository._row_to_turn(updated)
            pending_opts = dict(row["pending_options"] or {"message": row["user_message"]})
            session_id = str(row["session_id"])

        req = PlaygroundTurnRequest.model_validate(pending_opts)
        return await self.run_playground_turn(
            workspace_id=workspace_id,
            actor_id=actor_id,
            session_id=session_id,
            request=req,
            request_id=request_id,
            resume_turn_id=turn_id,
            approved=True,
        )

    async def retry_turn(
        self, workspace_id: str, actor_id: str, turn_id: str, request_id: str
    ) -> PlaygroundTurnView:
        async with self._engine.connect() as db:
            row = await PlaygroundRepository(db, workspace_id, actor_id).get_turn_row(turn_id)
            if row is None:
                raise AgentStudioError("not_found", "Playground turn not found", 404)
            pending_opts = dict(row["pending_options"] or {"message": row["user_message"]})
            session_id = str(row["session_id"])
        req = PlaygroundTurnRequest.model_validate(pending_opts)
        return await self.run_playground_turn(
            workspace_id=workspace_id,
            actor_id=actor_id,
            session_id=session_id,
            request=req,
            request_id=request_id,
            parent_turn_id=turn_id,
        )
