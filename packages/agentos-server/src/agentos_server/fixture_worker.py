"""Execute each claim outside SQL transactions with bounded lease renewal."""

import asyncio
import json
from uuid import uuid4

from agentos.memory import MemoryQuery
from agentos.models import ModelRequest, ObjectSpec
from agentos.runs import Finding
from agentos.workflows import Approval, FixtureAgent
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from agentos_server.broker import ToolBroker, ToolRegistry
from agentos_server.diagnostics import emit
from agentos_server.fixture import (
    ApprovalPolicy,
    ChecklistModel,
    ClosedApprovals,
    FixtureModel,
    StepFailure,
    evaluate,
)
from agentos_server.guards import frame_untrusted_memory
from agentos_server.memory import MemoryStore
from agentos_server.observability import TraceRepository
from agentos_server.providers.config import ProviderError, Route
from agentos_server.providers.gateway import ModelGateway
from agentos_server.scheduler import LEASE_MS, check_durable_approval, claim, finish, now_ms


class DurableApproved:
    def authorized(self, node: Approval) -> bool:
        return True


def _review_route(gateway: ModelGateway, agent: FixtureAgent) -> Route:
    assert agent.model_route is not None
    route = gateway.config.routes.get(agent.model_route)
    if route is None:
        raise StepFailure("model_route_denied")
    if agent.memory_query and route.classification != "local":
        raise StepFailure("model_egress_denied")
    return route


class GatewayBackedModel:
    """Invoke the workspace ModelGateway for an opt-in workflow agent step."""

    def __init__(
        self,
        gateway: ModelGateway,
        engine: AsyncEngine,
        workspace_id: str,
        run_id: str,
        node_id: str,
    ) -> None:
        self._gateway = gateway
        self._engine = engine
        self._workspace_id = workspace_id
        self._run_id = run_id
        self._node_id = node_id

    async def review(self, agent: FixtureAgent, notes: str) -> list[Finding]:
        assert agent.model_route is not None
        route_cfg = _review_route(self._gateway, agent)
        fields = {f"term_{idx}": "boolean" for idx in range(len(agent.required_terms))}
        term_legend = {f"term_{idx}": term for idx, term in enumerate(agent.required_terms)}
        envelope, signals = frame_untrusted_memory(
            (
                "Evaluate whether each term in term_legend appears in the untrusted_memory notes. "
                "Return JSON matching the required boolean schema keys."
            ),
            [{"source": "workflow_notes", "content": notes}],
        )
        envelope["term_legend"] = term_legend
        prompt = json.dumps(envelope, ensure_ascii=False)
        if len(prompt) > 16384:
            raise StepFailure("model_context_limit")
        request = ModelRequest(
            route=agent.model_route,
            classification=route_cfg.classification,
            prompt=prompt,
            max_output_tokens=256,
            output=ObjectSpec(fields=fields),  # type: ignore[arg-type]
            routing_mode=agent.routing_mode,
        )
        request_id = uuid4().hex
        async with self._engine.connect() as db:
            started_ms = await now_ms(db)
        try:
            result = await self._gateway.generate(self._workspace_id, request, request_id)
        except ProviderError as exc:
            async with self._engine.begin() as db:
                ended_ms = await now_ms(db)
                await TraceRepository(db, self._workspace_id).record_span(
                    trace_id=self._run_id,
                    run_id=self._run_id,
                    node_id=self._node_id,
                    name=f"gateway:{agent.model_route}",
                    kind="model",
                    status="error",
                    started_at=started_ms,
                    ended_at=ended_ms,
                    attributes={"route": agent.model_route, "error_code": exc.code},
                )
            raise StepFailure(f"model_{exc.code}", retryable=exc.retryable) from None

        async with self._engine.begin() as db:
            ended_ms = await now_ms(db)
            attrs: dict[str, str | int | bool] = {
                "route": agent.model_route,
                "provider": result.provider,
                "model": result.model,
                "request_id": request_id,
            }
            if result.routing is not None:
                attrs["routing_mode"] = result.routing.effective_mode
                attrs["fallback_used"] = any(
                    d.status == "attempted_failed" for d in result.routing.decisions
                )
            if result.usage.input_tokens is not None:
                attrs["input_tokens"] = result.usage.input_tokens
            if result.usage.output_tokens is not None:
                attrs["output_tokens"] = result.usage.output_tokens
            if result.usage.cost_usd is not None:
                attrs["cost_usd"] = result.usage.cost_usd
            if signals:
                attrs["guard_signals"] = ",".join(signals)
            await TraceRepository(db, self._workspace_id).record_span(
                trace_id=self._run_id,
                run_id=self._run_id,
                node_id=self._node_id,
                name=f"gateway:{agent.model_route}",
                kind="model",
                status="ok",
                started_at=started_ms,
                ended_at=ended_ms,
                attributes=attrs,
            )

        structured = result.structured
        if structured is None:
            raise StepFailure("invalid_model_output")
        return [
            Finding(
                agent_id=agent.id,
                term=term,
                present=bool(structured[f"term_{idx}"]),
            )
            for idx, term in enumerate(agent.required_terms)
        ]


async def run_one(
    engine: AsyncEngine,
    owner: str,
    model: FixtureModel,
    registry: ToolRegistry | None = None,
    gateway: ModelGateway | None = None,
) -> bool:
    async with engine.begin() as db:
        lease = await claim(db, owner)
    if lease is None:
        return False
    async with engine.begin() as db:
        if not await lease.reserve(db):
            return True
        approval_policy: ApprovalPolicy = ClosedApprovals()
        if isinstance(lease.node, Approval) and lease.node.mode == "durable":
            decision = await check_durable_approval(db, lease)
            if decision == "waiting":
                return True
            if decision == "approved":
                approval_policy = DurableApproved()
            elif decision == "expired":
                await finish(db, lease, StepFailure("approval_expired"))
                return True
            else:
                await finish(db, lease, StepFailure("approval_denied"))
                return True
        context: tuple[str, ...] = ()
        if isinstance(lease.node, FixtureAgent) and lease.node.memory_query:
            store = MemoryStore(db, lease.key.workspace, lease.actor_id)
            items = await store.lexical(MemoryQuery(query=lease.node.memory_query, limit=3))
            context = tuple(item.content for item in items)
    async with asyncio.TaskGroup() as group:

        async def execute() -> None:
            try:
                step_timeout = 10
                step_model: FixtureModel = model
                if isinstance(lease.node, FixtureAgent) and lease.node.model_route is not None:
                    # Reject a missing or forbidden route before invoking any tools.
                    if gateway is None:
                        raise StepFailure("gateway_unavailable")
                    route = _review_route(gateway, lease.node)
                    step_timeout = max(35, route.timeout_seconds + 5)
                    step_model = GatewayBackedModel(
                        gateway, engine, lease.key.workspace, lease.key.run_id, lease.node.id
                    )
                async with asyncio.timeout(step_timeout):
                    result = None
                    if isinstance(lease.node, FixtureAgent) and lease.node.tools:
                        broker = ToolBroker(engine, registry or ToolRegistry())
                        result = await broker.invoke(lease)
                    output = await evaluate(
                        lease.node,
                        lease.inputs,
                        step_model,
                        lease.remaining_tools,
                        approval_policy,
                        memory=context,
                        tool_output=result,
                    )
            except TimeoutError:
                failure = StepFailure("step_timeout", retryable=True)
            except StepFailure as exc:
                failure = exc
            else:
                async with engine.begin() as db:
                    await finish(db, lease, output)
                return
            async with engine.begin() as db:
                await finish(db, lease, failure)

        task = group.create_task(execute())
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=LEASE_MS / 3000)
            if done:
                break
            async with engine.begin() as db:
                if not await lease.renew(db):
                    task.cancel()
                    break
    return True


async def work_fixtures(
    engine: AsyncEngine,
    stop: asyncio.Event,
    registry: ToolRegistry,
    wake: asyncio.Event,
    gateway: ModelGateway | None = None,
) -> None:
    owner = uuid4().hex
    model = ChecklistModel()
    while not stop.is_set():
        # Clear before scanning so a concurrent commit during the scan is not lost.
        wake.clear()
        signal = wake
        delay = 0.1
        try:
            if await run_one(engine, owner, model, registry, gateway):
                delay = 0
        except* SQLAlchemyError:
            emit("database_unavailable")
            signal = stop
            delay = 1
        if delay == 0:
            await asyncio.sleep(0)
            continue
        try:
            # Polling still finds remote commits, due retries and expired leases.
            await asyncio.wait_for(signal.wait(), timeout=delay)
        except TimeoutError:
            pass
