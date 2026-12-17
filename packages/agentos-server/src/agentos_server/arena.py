"""Model Arena: side-by-side measured model comparison extending ModelGateway and SQL accounting."""

from __future__ import annotations

import json
import time
from decimal import Decimal
from typing import Any
from uuid import uuid4

from agentos.arena import (
    ArenaCandidateResult,
    ArenaCandidateSpec,
    ArenaRunRequest,
    ArenaRunView,
)
from agentos.models import ModelRequest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from agentos_server.database import arena_runs
from agentos_server.guards import contains_secret, redact_secrets
from agentos_server.observability import TraceRepository
from agentos_server.providers.config import ProviderError
from agentos_server.providers.gateway import ModelGateway
from agentos_server.providers.ledger import inspect_usage
from agentos_server.providers.responses import validate_object
from agentos_server.scheduler import now_ms


class ArenaError(ValueError):
    def __init__(self, code: str, title: str, status: int = 422) -> None:
        super().__init__(title)
        self.code = code
        self.title = title
        self.status = status


def _format_usd(nanos: int | None) -> str | None:
    if nanos is None:
        return None
    return format(Decimal(nanos).scaleb(-9), "f")


def _score_expected_terms(
    text: str, structured: dict[str, Any] | None, expected: dict[str, bool]
) -> tuple[float, bool, dict[str, bool]]:
    haystack = text.lower()
    if structured is not None:
        haystack += "\n" + json.dumps(structured, sort_keys=True).lower()
    details: dict[str, bool] = {}
    matched = 0
    for term, want_present in expected.items():
        actual = term.lower() in haystack
        details[term] = actual
        if actual == want_present:
            matched += 1
    score = round(matched / len(expected), 4)
    return score, matched == len(expected), details


class ArenaRepository:
    def __init__(self, db: AsyncConnection, workspace_id: str) -> None:
        self._db = db
        self._workspace = workspace_id

    @staticmethod
    def _row_to_view(row: dict[str, Any]) -> ArenaRunView:
        return ArenaRunView(
            id=str(row["id"]),
            workspace_id=str(row["workspace_id"]),
            actor_id=str(row["actor_id"]),
            name=str(row["name"]),
            task_prompt=str(row["task_prompt"]),
            paid_authorized=bool(row["paid_authorized"]),
            created_at=int(row["created_at"]),
            results=[ArenaCandidateResult.model_validate(item) for item in (row["results"] or [])],
        )

    async def list_runs(self, *, limit: int = 50) -> list[ArenaRunView]:
        rows = (
            await self._db.execute(
                select(arena_runs)
                .where(arena_runs.c.workspace_id == self._workspace)
                .order_by(arena_runs.c.created_at.desc(), arena_runs.c.id)
                .limit(max(1, min(limit, 200)))
            )
        ).mappings()
        return [self._row_to_view(dict(r)) for r in rows]

    async def get(self, arena_id: str) -> ArenaRunView | None:
        row = (
            (
                await self._db.execute(
                    select(arena_runs).where(
                        arena_runs.c.workspace_id == self._workspace,
                        arena_runs.c.id == arena_id,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        return self._row_to_view(dict(row)) if row is not None else None


class ModelArenaService:
    """Compare configured models on identical tasks using real measured gateway metrics."""

    def __init__(self, engine: AsyncEngine, gateway: ModelGateway | None) -> None:
        self._engine = engine
        self._gateway = gateway

    async def _evaluate_candidate(
        self,
        *,
        workspace_id: str,
        arena_id: str,
        request: ArenaRunRequest,
        cand: ArenaCandidateSpec,
    ) -> ArenaCandidateResult:
        assert self._gateway is not None
        route_cfg = self._gateway.config.routes.get(cand.route)
        if route_cfg is None:
            return ArenaCandidateResult(
                label=cand.label,
                route=cand.route,
                provider=cand.provider,
                routing_mode=cand.routing_mode,
                status="blocked",
                error_code="route_denied",
                latency_ms=0,
            )

        max_cost = request.max_cost_nanos_per_candidate
        if not request.authorize_paid and max_cost is None:
            max_cost = 0

        model_req = ModelRequest(
            route=cand.route,
            classification=route_cfg.classification,
            prompt=request.prompt,
            system_prompt=request.system_prompt,
            temperature=request.temperature,
            provider_override=cand.provider,
            max_output_tokens=request.max_output_tokens,
            tools=request.tools,
            output=request.structured_output,
            routing_mode=cand.routing_mode,
            max_cost_nanos=max_cost,
        )

        # Dry-run explain BEFORE dispatch to enforce explicit paid authorization!
        try:
            explanation = self._gateway.explain(model_req, streaming=False)
        except ProviderError as exc:
            return ArenaCandidateResult(
                label=cand.label,
                route=cand.route,
                provider=cand.provider,
                routing_mode=cand.routing_mode,
                status="blocked",
                error_code=exc.code,
                latency_ms=0,
            )

        if explanation.selected_provider is None:
            # Flag paid candidates skipped due to zero cap when authorize_paid=False
            reason = explanation.decisions[0].reason if explanation.decisions else "route_denied"
            if (
                not request.authorize_paid
                and cand.provider is not None
                and cand.provider in self._gateway.config.providers
                and not self._gateway.config.providers[cand.provider].is_free
            ):
                reason = "paid_authorization_required"
            return ArenaCandidateResult(
                label=cand.label,
                route=cand.route,
                provider=cand.provider,
                model=(
                    self._gateway.config.providers[cand.provider].model
                    if cand.provider and cand.provider in self._gateway.config.providers
                    else None
                ),
                routing_mode=cand.routing_mode,
                local=(
                    self._gateway.config.providers[cand.provider].local
                    if cand.provider and cand.provider in self._gateway.config.providers
                    else None
                ),
                is_free=(
                    self._gateway.config.providers[cand.provider].is_free
                    if cand.provider and cand.provider in self._gateway.config.providers
                    else None
                ),
                status="blocked",
                error_code=reason,
                latency_ms=0,
            )

        selected_prov = self._gateway.config.providers[explanation.selected_provider]
        if not selected_prov.is_free and not request.authorize_paid:
            return ArenaCandidateResult(
                label=cand.label,
                route=cand.route,
                provider=explanation.selected_provider,
                model=selected_prov.model,
                routing_mode=cand.routing_mode,
                local=selected_prov.local,
                is_free=selected_prov.is_free,
                status="blocked",
                error_code="paid_authorization_required",
                latency_ms=0,
            )

        req_id = uuid4().hex
        async with self._engine.connect() as db:
            started_ts = await now_ms(db)
        t0 = time.perf_counter()
        try:
            result = await self._gateway.generate(workspace_id, model_req, req_id)
        except ProviderError as exc:
            latency_ms = max(0, int((time.perf_counter() - t0) * 1000))
            async with self._engine.begin() as db:
                ended_ts = await now_ms(db)
                await TraceRepository(db, workspace_id).record_span(
                    trace_id=arena_id,
                    name=f"arena:{cand.label}",
                    kind="eval",
                    status="error",
                    started_at=started_ts,
                    ended_at=ended_ts,
                    attributes={"route": cand.route, "error_code": exc.code},
                )
            return ArenaCandidateResult(
                label=cand.label,
                route=cand.route,
                provider=explanation.selected_provider,
                model=selected_prov.model,
                routing_mode=cand.routing_mode,
                local=selected_prov.local,
                is_free=selected_prov.is_free,
                status="failed",
                error_code=exc.code,
                latency_ms=latency_ms,
                structured_valid=False if request.structured_output is not None else None,
                tool_calls_valid=False if request.tools else None,
            )

        latency_ms = max(0, int((time.perf_counter() - t0) * 1000))
        actual_prov = self._gateway.config.providers[result.provider]
        usage_rows = await inspect_usage(self._engine, workspace_id, req_id)
        cost_nanos: int | None = 0
        for ur in usage_rows:
            if ur.charged_nanos is None:
                cost_nanos = None
                break
            cost_nanos = (cost_nanos or 0) + ur.charged_nanos

        in_tok = result.usage.input_tokens
        out_tok = result.usage.output_tokens
        tot_tok = (in_tok + out_tok) if (in_tok is not None and out_tok is not None) else None

        structured_valid: bool | None = None
        if request.structured_output is not None:
            structured_valid = result.structured is not None

        tool_calls_valid: bool | None = None
        if request.tools:
            tool_specs = {t.name: t.parameters for t in request.tools}
            if not result.tools:
                tool_calls_valid = False
            else:
                valid = True
                for tc in result.tools:
                    schema = tool_specs.get(tc.name)
                    if schema is None:
                        valid = False
                        break
                    try:
                        validate_object(schema, tc.arguments)
                    except ProviderError:
                        valid = False
                        break
                tool_calls_valid = valid

        eval_score: float | None = None
        eval_passed: bool | None = None
        eval_details: dict[str, bool] | None = None
        if request.expected_terms is not None:
            eval_score, eval_passed, eval_details = _score_expected_terms(
                result.text, result.structured, request.expected_terms
            )

        async with self._engine.begin() as db:
            ended_ts = await now_ms(db)
            await TraceRepository(db, workspace_id).record_span(
                trace_id=arena_id,
                name=f"arena:{cand.label}",
                kind="eval",
                status="ok",
                started_at=started_ts,
                ended_at=ended_ts,
                attributes={
                    "provider": result.provider,
                    "model": result.model,
                    "latency_ms": latency_ms,
                    "total_tokens": tot_tok or 0,
                },
            )

        return ArenaCandidateResult(
            label=cand.label,
            route=cand.route,
            provider=result.provider,
            model=result.model,
            routing_mode=cand.routing_mode,
            local=actual_prov.local,
            is_free=actual_prov.is_free,
            status="succeeded",
            attempt_id=result.attempt_id,
            latency_ms=latency_ms,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=tot_tok,
            cost_nanos=cost_nanos,
            cost_usd=result.usage.cost_usd or _format_usd(cost_nanos),
            structured_valid=structured_valid,
            structured_output=result.structured,
            tool_calls_count=len(result.tools),
            tool_calls_valid=tool_calls_valid,
            tool_calls=result.tools,
            eval_score=eval_score,
            eval_passed=eval_passed,
            eval_details=eval_details,
            output_text=redact_secrets(result.text)[:4000],
        )

    async def run_comparison(
        self, *, workspace_id: str, actor_id: str, request: ArenaRunRequest
    ) -> ArenaRunView:
        if contains_secret(request.model_dump()):
            raise ArenaError(
                "secret_detected", "Remove credentials and private keys before submitting", 422
            )
        if self._gateway is None:
            raise ArenaError(
                "gateway_unavailable",
                "Start AgentOS with --enable-gateway and private gateway.json to run Model Arena",
                503,
            )

        arena_id = uuid4().hex
        results: list[ArenaCandidateResult] = []
        # Run candidates sequentially so SQL budget holds & rate limits never spuriously contend
        for cand in request.candidates:
            res = await self._evaluate_candidate(
                workspace_id=workspace_id,
                arena_id=arena_id,
                request=request,
                cand=cand,
            )
            results.append(res)

        async with self._engine.begin() as db:
            ts = await now_ms(db)
            await db.execute(
                arena_runs.insert().values(
                    workspace_id=workspace_id,
                    id=arena_id,
                    actor_id=actor_id,
                    name=request.name,
                    task_prompt=redact_secrets(request.prompt),
                    paid_authorized=request.authorize_paid,
                    results=[r.model_dump(mode="json") for r in results],
                    created_at=ts,
                )
            )
        return ArenaRunView(
            id=arena_id,
            workspace_id=workspace_id,
            actor_id=actor_id,
            name=request.name,
            task_prompt=redact_secrets(request.prompt),
            paid_authorized=request.authorize_paid,
            created_at=ts,
            results=results,
        )
