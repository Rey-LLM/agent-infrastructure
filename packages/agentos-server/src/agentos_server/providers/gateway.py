"""Bounded Free & Budget model routing with transparent explanations and SQL accounting."""

import asyncio
import json
import math
import time
from collections import OrderedDict
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, Literal

from agentos.models import (
    CandidateDecision,
    ModelEvent,
    ModelRequest,
    ModelResult,
    ProviderDiscoveryResult,
    ProviderHealthView,
    RoutingExplanation,
)
from agentos.workflows import RoutingMode
from sqlalchemy.ext.asyncio import AsyncEngine

from agentos_server.providers.config import GatewayConfig, Provider, ProviderError
from agentos_server.providers.ledger import reserve, settle
from agentos_server.providers.requests import build_request
from agentos_server.providers.responses import Decoder
from agentos_server.providers.transport import discover_local_provider, dispatch

Transport = Callable[[Provider, dict[str, Any], bool, float], AsyncGenerator[dict[str, Any], None]]

QUALITY_RANK = {"economy": 1, "standard": 2, "high": 3}


async def _finish_settlement[T](operation: Coroutine[Any, Any, T]) -> T:
    """Keep a strong reference and drain the DB write even on repeated cancellation."""
    write = asyncio.create_task(operation)
    cancelled = False
    while not write.done():
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            cancelled = True
    result = write.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


@dataclass(eq=False)
class _RateHold:
    started: float
    tokens: int


@dataclass
class Breaker:
    failures: int = 0
    reopen_at: float = 0.0
    probing: bool = False
    rate_limited_until: float = 0.0
    rate_limit_hits: int = 0
    last_error_code: str | None = None
    recent_calls: OrderedDict[_RateHold, None] = field(default_factory=OrderedDict)
    recent_tokens: int = 0

    def _prune(self, now: float) -> None:
        cutoff = now - 60.0
        while self.recent_calls:
            oldest = next(iter(self.recent_calls))
            if oldest.started > cutoff:
                break
            self.release(oldest)

    def release(self, hold: _RateHold) -> None:
        if hold in self.recent_calls:
            del self.recent_calls[hold]
            self.recent_tokens -= hold.tokens

    def reconcile(self, hold: _RateHold, actual: int) -> None:
        if hold in self.recent_calls:
            self.recent_tokens += actual - hold.tokens
            hold.tokens = actual

    def recent_rpm(self, now: float) -> int:
        self._prune(now)
        return len(self.recent_calls)

    def check_state(
        self,
        now: float,
        *,
        rpm_limit: int | None = None,
        tpm_limit: int | None = None,
        tokens: int = 0,
    ) -> tuple[str | None, int | None]:
        self._prune(now)
        if self.rate_limited_until > now:
            return "rate_limit_cooldown", max(1, math.ceil(self.rate_limited_until - now))
        if tpm_limit is not None and tokens > tpm_limit:
            return "rate_limit_cooldown", 60
        excess_calls = len(self.recent_calls) + 1 - rpm_limit if rpm_limit else 0
        excess_tokens = self.recent_tokens + tokens - tpm_limit if tpm_limit else 0
        if excess_calls > 0 or excess_tokens > 0:
            # Multiple holds may have to expire before a large request fits.
            for entry in self.recent_calls:
                excess_calls -= 1
                excess_tokens -= entry.tokens
                if excess_calls <= 0 and excess_tokens <= 0:
                    wait = max(1, math.ceil(60.0 - (now - entry.started)))
                    return "rate_limit_cooldown", wait
        if self.reopen_at > now or self.probing:
            wait = max(1, math.ceil(self.reopen_at - now)) if self.reopen_at > now else 1
            return "circuit_open", wait
        return None, None

    def allow(
        self,
        now: float,
        *,
        rpm_limit: int | None = None,
        tpm_limit: int | None = None,
        tokens: int = 0,
    ) -> bool:
        blocked, _ = self.check_state(now, rpm_limit=rpm_limit, tpm_limit=tpm_limit, tokens=tokens)
        if blocked is not None:
            return False
        self.probing = self.failures >= 3
        return True

    def record_attempt(self, now: float, tokens: int = 0) -> _RateHold:
        self._prune(now)
        hold = _RateHold(now, tokens)
        # Admissions normally arrive in monotonic order.
        if self.recent_calls and next(reversed(self.recent_calls)).started > now:
            ordered = sorted((*self.recent_calls, hold), key=lambda item: item.started)
            self.recent_calls = OrderedDict.fromkeys(ordered)
        else:
            self.recent_calls[hold] = None
        self.recent_tokens += tokens
        return hold

    def record(self, error: ProviderError | None) -> None:
        self.probing = False
        if error is None:
            self.failures = 0
            self.reopen_at = 0.0
            self.last_error_code = None
            return
        self.last_error_code = error.code
        now = time.monotonic()
        if error.code == "rate_limited":
            self.rate_limit_hits += 1
        if error.retry_after_seconds is not None:
            self.rate_limited_until = max(self.rate_limited_until, now + error.retry_after_seconds)
        if error.retryable or error.code in {
            "provider_timeout",
            "provider_http",
            "tls_failure",
            "provider_auth",
            "provider_error",
            "interrupted_response",
            "usage_limit",
        }:
            self.failures += 1
            if self.failures >= 3:
                self.reopen_at = now + 30.0

    def health_view(self, name: str, provider: Provider, now: float) -> ProviderHealthView:
        blocked, cooldown = self.check_state(
            now, rpm_limit=provider.rpm_limit, tpm_limit=provider.tpm_limit, tokens=1
        )
        status: Literal["healthy", "degraded", "rate_limited", "circuit_open"] = "healthy"
        if blocked == "rate_limit_cooldown":
            status = "rate_limited"
        elif blocked == "circuit_open":
            status = "circuit_open"
        elif self.failures > 0:
            status = "degraded"
        return ProviderHealthView(
            provider=name,
            family=provider.family,
            model=provider.model,
            local=provider.local,
            tier=provider.effective_tier,
            is_free=provider.is_free,
            status=status,
            consecutive_failures=self.failures,
            rate_limit_hits=self.rate_limit_hits,
            cooldown_remaining_seconds=cooldown or 0,
            recent_rpm=self.recent_rpm(now),
            rpm_limit=provider.rpm_limit,
            last_error_code=self.last_error_code,
        )


@dataclass
class _PlannedCandidate:
    index: int
    name: str
    provider: Provider
    body: dict[str, Any]
    estimated_input: int
    estimated_cost_nanos: int | None


class ModelGateway:
    def __init__(
        self, engine: AsyncEngine, config: GatewayConfig, transport: Transport = dispatch
    ) -> None:
        self.engine = engine
        self.config = config
        self.transport = transport
        self.breakers = {name: Breaker() for name in config.providers}
        self.slots = asyncio.Semaphore(8)

    def health_snapshot(self) -> list[ProviderHealthView]:
        now = time.monotonic()
        return [
            self.breakers[name].health_view(name, provider, now)
            for name, provider in sorted(self.config.providers.items())
        ]

    async def discover_providers(self) -> list[ProviderDiscoveryResult]:
        tasks = [
            discover_local_provider(name, provider)
            for name, provider in sorted(self.config.providers.items())
        ]
        return list(await asyncio.gather(*tasks))

    def _plan_candidates(
        self, request: ModelRequest, *, streaming: bool = False
    ) -> tuple[RoutingMode, list[_PlannedCandidate], list[CandidateDecision], ProviderError]:
        route = self.config.routes.get(request.route)
        if route is None or request.classification != route.classification:
            raise ProviderError("route_denied")
        if (
            request.provider_override is not None
            and request.provider_override not in route.candidates
        ):
            raise ProviderError("route_denied")

        effective_mode: RoutingMode = request.routing_mode or route.default_mode
        now = time.monotonic()
        eligible: list[_PlannedCandidate] = []
        skipped: list[CandidateDecision] = []
        last_error = ProviderError("unsupported_capability")

        for idx, name in enumerate(route.candidates):
            provider = self.config.providers[name]

            def _skip(
                reason: str,
                *,
                estimated_input: int | None = None,
                estimated_cost: int | None = None,
                cooldown: int | None = None,
                prov: Provider = provider,
                alias: str = name,
            ) -> None:
                skipped.append(
                    CandidateDecision(
                        provider=alias,
                        model=prov.model,
                        family=prov.family,
                        local=prov.local,
                        tier=prov.effective_tier,
                        quality_tier=prov.quality_tier,
                        is_free=prov.is_free,
                        status="skipped",
                        reason=reason,
                        estimated_cost_nanos=estimated_cost,
                        estimated_input_tokens=estimated_input,
                        cooldown_remaining_seconds=cooldown,
                    )
                )

            if request.continuation and request.continuation.provider != name:
                _skip("continuation_pinned")
                continue
            if request.provider_override and request.provider_override != name:
                _skip("provider_pinned")
                continue
            if request.classification == "local" and not provider.local:
                raise ProviderError("egress_denied")
            if effective_mode == "local_only" and not provider.local:
                _skip("non_local_denied")
                last_error = ProviderError("non_local_denied")
                continue
            if effective_mode == "free_only":
                if provider.price is None:
                    _skip("unpriced_not_free")
                    last_error = ProviderError("unpriced_not_free")
                    continue
                if not provider.is_free:
                    _skip("paid_denied_in_free_mode")
                    last_error = ProviderError("paid_denied_in_free_mode")
                    continue
            if (
                (streaming and not provider.streaming)
                or (request.tools and not provider.tools)
                or (request.output and not provider.structured)
            ):
                _skip("capability_mismatch")
                continue
            body = build_request(provider, request, streaming)
            estimated = len(json.dumps(body, ensure_ascii=False).encode("utf-8")) + 64
            effective_context = (
                min(provider.context_tokens, request.max_context_tokens)
                if request.max_context_tokens is not None
                else provider.context_tokens
            )
            if estimated + request.max_output_tokens > effective_context:
                _skip("context_limit", estimated_input=estimated)
                last_error = ProviderError("context_limit")
                continue
            estimated_cost = (
                provider.price.cost(estimated, request.max_output_tokens)
                if provider.price is not None
                else None
            )
            workspace_cap = self.config.max_cost_nanos
            if provider.price is None and (
                effective_mode == "budget_controlled"
                or workspace_cap is not None
                or request.max_cost_nanos is not None
            ):
                _skip("unpriced_route", estimated_input=estimated)
                last_error = ProviderError("unpriced_route")
                continue
            # Exclude impossible holds before ranking. SQL still checks the current
            # workspace balance under lock and aborts on concurrent exhaustion.
            hold_cost = (
                provider.price.cost(provider.context_tokens, request.max_output_tokens)
                if provider.price is not None
                else None
            )
            reason = None
            if (
                request.max_cost_nanos is not None
                and hold_cost is not None
                and hold_cost > request.max_cost_nanos
            ):
                reason = "request_budget_exceeded"
            elif provider.context_tokens > self.config.max_tokens or (
                workspace_cap is not None and hold_cost is not None and hold_cost > workspace_cap
            ):
                reason = "workspace_budget_exceeded"
            if reason:
                _skip(reason, estimated_input=estimated, estimated_cost=estimated_cost)
                last_error = ProviderError("budget_exhausted")
                continue
            blocked, cooldown = self.breakers[name].check_state(
                now,
                rpm_limit=provider.rpm_limit,
                tpm_limit=provider.tpm_limit,
                tokens=estimated + request.max_output_tokens,
            )
            if blocked is not None:
                _skip(
                    blocked,
                    estimated_input=estimated,
                    estimated_cost=estimated_cost,
                    cooldown=cooldown,
                )
                last_error = ProviderError(
                    "rate_limited" if blocked == "rate_limit_cooldown" else "circuit_open"
                )
                continue

            eligible.append(
                _PlannedCandidate(
                    index=idx,
                    name=name,
                    provider=provider,
                    body=body,
                    estimated_input=estimated,
                    estimated_cost_nanos=estimated_cost,
                )
            )

        if effective_mode == "free_only":
            eligible.sort(
                key=lambda c: (
                    0 if c.provider.local else 1,
                    -QUALITY_RANK[c.provider.quality_tier],
                    c.index,
                )
            )
        elif effective_mode == "local_only":
            eligible.sort(
                key=lambda c: (
                    -QUALITY_RANK[c.provider.quality_tier],
                    -c.provider.context_tokens,
                    c.index,
                )
            )
        elif effective_mode == "budget_controlled":
            eligible.sort(
                key=lambda c: (
                    c.estimated_cost_nanos if c.estimated_cost_nanos is not None else 10**18,
                    0 if c.provider.local else 1,
                    -QUALITY_RANK[c.provider.quality_tier],
                    c.index,
                )
            )
        elif effective_mode == "quality_first":
            eligible.sort(
                key=lambda c: (
                    -QUALITY_RANK[c.provider.quality_tier],
                    -c.provider.context_tokens,
                    c.estimated_cost_nanos if c.estimated_cost_nanos is not None else 10**18,
                    c.index,
                )
            )

        return effective_mode, eligible, skipped, last_error

    def explain(self, request: ModelRequest, *, streaming: bool = False) -> RoutingExplanation:
        """Dry-run routing explanation with zero provider calls and zero budget consumption."""
        effective_mode, eligible, skipped, last_error = self._plan_candidates(
            request, streaming=streaming
        )
        decisions: list[CandidateDecision] = []
        for pos, cand in enumerate(eligible):
            decisions.append(
                CandidateDecision(
                    provider=cand.name,
                    model=cand.provider.model,
                    family=cand.provider.family,
                    local=cand.provider.local,
                    tier=cand.provider.effective_tier,
                    quality_tier=cand.provider.quality_tier,
                    is_free=cand.provider.is_free,
                    status="selected" if pos == 0 else "fallback_eligible",
                    reason="selected" if pos == 0 else "fallback_ready",
                    estimated_cost_nanos=cand.estimated_cost_nanos,
                    estimated_input_tokens=cand.estimated_input,
                )
            )
        decisions.extend(skipped)
        selected = eligible[0] if eligible else None
        if selected is not None:
            cost_note = (
                f"est_cost_nanos={selected.estimated_cost_nanos}"
                if selected.estimated_cost_nanos is not None
                else "unpriced"
            )
            summary = (
                f"Mode '{effective_mode}' selected '{selected.name}' ({selected.provider.model}, "
                f"tier={selected.provider.effective_tier}, {cost_note}) with "
                f"{len(eligible) - 1} fallback(s) and {len(skipped)} skipped candidate(s)."
            )
        else:
            summary = (
                f"Mode '{effective_mode}' found no eligible candidate for route "
                f"'{request.route}' ({last_error.code})."
            )
        return RoutingExplanation(
            route=request.route,
            effective_mode=effective_mode,
            classification=request.classification,
            selected_provider=selected.name if selected else None,
            selected_model=selected.provider.model if selected else None,
            estimated_cost_nanos=selected.estimated_cost_nanos if selected else None,
            summary=summary,
            decisions=tuple(decisions),
        )

    async def generate(self, scope: str, request: ModelRequest, request_id: str) -> ModelResult:
        async with aclosing(self.stream(scope, request, request_id, streaming=False)) as events:
            async for event in events:
                if event.result is not None:
                    return event.result
        raise ProviderError("empty_response")

    async def stream(
        self, scope: str, request: ModelRequest, request_id: str, *, streaming: bool = True
    ) -> AsyncGenerator[ModelEvent, None]:
        route = self.config.routes.get(request.route)
        if route is None or request.classification != route.classification:
            raise ProviderError("route_denied")
        if (
            request.provider_override is not None
            and request.provider_override not in route.candidates
        ):
            raise ProviderError("route_denied")
        if self.slots.locked():
            raise ProviderError("gateway_busy")
        deadline = time.monotonic() + route.timeout_seconds
        async with self.slots:
            effective_mode, eligible, skipped, last = self._plan_candidates(
                request, streaming=streaming
            )
            attempted_decisions: list[CandidateDecision] = []
            for pos, cand in enumerate(eligible):
                name = cand.name
                provider = cand.provider
                if time.monotonic() >= deadline:
                    raise ProviderError("route_timeout")
                breaker = self.breakers[name]
                now = time.monotonic()
                tokens = cand.estimated_input + request.max_output_tokens
                if not breaker.allow(
                    now, rpm_limit=provider.rpm_limit, tpm_limit=provider.tpm_limit, tokens=tokens
                ):
                    blocked, cooldown = breaker.check_state(
                        now,
                        rpm_limit=provider.rpm_limit,
                        tpm_limit=provider.tpm_limit,
                        tokens=tokens,
                    )
                    attempted_decisions.append(
                        CandidateDecision(
                            provider=name,
                            model=provider.model,
                            family=provider.family,
                            local=provider.local,
                            tier=provider.effective_tier,
                            quality_tier=provider.quality_tier,
                            is_free=provider.is_free,
                            status="skipped",
                            reason=blocked or "circuit_open",
                            estimated_cost_nanos=cand.estimated_cost_nanos,
                            estimated_input_tokens=cand.estimated_input,
                            cooldown_remaining_seconds=cooldown,
                        )
                    )
                    last = ProviderError(
                        "rate_limited" if blocked == "rate_limit_cooldown" else "circuit_open"
                    )
                    continue
                # The check and local hold share one event-loop turn, before SQL can yield.
                hold = breaker.record_attempt(now, tokens)
                try:
                    attempt = await reserve(
                        self.engine,
                        scope,
                        self.config,
                        request,
                        request_id,
                        name,
                        cand.estimated_input,
                    )
                except BaseException:
                    breaker.probing = False
                    breaker.release(hold)
                    raise
                decoder = Decoder(provider.family, streaming)
                start = time.monotonic()
                error: ProviderError | None = ProviderError("interrupted_response")
                visible = False
                try:
                    remaining = deadline - start
                    if remaining <= 0:
                        raise ProviderError("route_timeout", rejected=True)
                    source = self.transport(provider, cand.body, streaming, remaining)
                    async with aclosing(source) as frames:
                        async for frame in frames:
                            delta = decoder.consume(frame)
                            if streaming and delta and not request.output:
                                visible = True
                                yield ModelEvent(type="delta", text=delta)
                    calls, structured = decoder.finish(request)
                    error = None
                except ProviderError as exc:
                    error = exc
                finally:
                    incoming, outgoing = decoder.inputs, decoder.outputs
                    if (outgoing or 0) > request.max_output_tokens or (incoming or 0) + (
                        outgoing or 0
                    ) > provider.context_tokens:
                        error = ProviderError("usage_limit")
                    breaker.record(error)
                    # Untrusted or incomplete counts retain the bounded SQL hold.
                    if error and (
                        not decoder.complete
                        or error.code
                        in (
                            "usage_limit",
                            "invalid_usage",
                            "duplicate_completion",
                            "malformed_response",
                            "truncated_stream",
                        )
                    ):
                        incoming, outgoing = None, None
                    if incoming is not None and outgoing is not None:
                        breaker.reconcile(hold, incoming + outgoing)
                    usage = await _finish_settlement(
                        settle(
                            self.engine,
                            scope,
                            attempt,
                            provider,
                            incoming,
                            outgoing,
                            int((time.monotonic() - start) * 1000),
                            error,
                        )
                    )
                if error:
                    attempted_decisions.append(
                        CandidateDecision(
                            provider=name,
                            model=provider.model,
                            family=provider.family,
                            local=provider.local,
                            tier=provider.effective_tier,
                            quality_tier=provider.quality_tier,
                            is_free=provider.is_free,
                            status="attempted_failed",
                            reason=error.code,
                            estimated_cost_nanos=cand.estimated_cost_nanos,
                            estimated_input_tokens=cand.estimated_input,
                        )
                    )
                    if (
                        visible
                        or decoder.proposals
                        or request.continuation
                        or not error.retryable
                        or not error.rejected
                    ):
                        raise error
                    last = error
                    continue

                final_decisions = list(attempted_decisions)
                final_decisions.append(
                    CandidateDecision(
                        provider=name,
                        model=provider.model,
                        family=provider.family,
                        local=provider.local,
                        tier=provider.effective_tier,
                        quality_tier=provider.quality_tier,
                        is_free=provider.is_free,
                        status="selected",
                        reason="fallback_selected" if attempted_decisions else "selected",
                        estimated_cost_nanos=cand.estimated_cost_nanos,
                        estimated_input_tokens=cand.estimated_input,
                    )
                )
                for rest in eligible[pos + 1 :]:
                    final_decisions.append(
                        CandidateDecision(
                            provider=rest.name,
                            model=rest.provider.model,
                            family=rest.provider.family,
                            local=rest.provider.local,
                            tier=rest.provider.effective_tier,
                            quality_tier=rest.provider.quality_tier,
                            is_free=rest.provider.is_free,
                            status="fallback_eligible",
                            reason="fallback_ready",
                            estimated_cost_nanos=rest.estimated_cost_nanos,
                            estimated_input_tokens=rest.estimated_input,
                        )
                    )
                final_decisions.extend(skipped)
                fallback_note = (
                    f" after {len(attempted_decisions)} fallback attempt(s)"
                    if attempted_decisions
                    else ""
                )
                explanation = RoutingExplanation(
                    route=request.route,
                    effective_mode=effective_mode,
                    classification=request.classification,
                    selected_provider=name,
                    selected_model=provider.model,
                    estimated_cost_nanos=cand.estimated_cost_nanos,
                    summary=(
                        f"Mode '{effective_mode}' fulfilled request via '{name}' "
                        f"({provider.model}){fallback_note}."
                    ),
                    decisions=tuple(final_decisions),
                )
                result = ModelResult(
                    attempt_id=attempt,
                    provider=name,
                    model=provider.model,
                    text=decoder.text,
                    structured=structured,
                    tools=calls,
                    usage=usage,
                    routing=explanation,
                )
                yield ModelEvent(type="completed", result=result)
                return
        raise last
