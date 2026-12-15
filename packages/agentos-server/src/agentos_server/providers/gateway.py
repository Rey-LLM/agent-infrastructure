"""Bounded model routing with durable, workspace-scoped accounting."""

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any

from agentos.models import ModelEvent, ModelRequest, ModelResult
from sqlalchemy.ext.asyncio import AsyncEngine

from agentos_server.providers.config import GatewayConfig, Provider, ProviderError
from agentos_server.providers.ledger import reserve, settle
from agentos_server.providers.requests import build_request
from agentos_server.providers.responses import Decoder
from agentos_server.providers.transport import dispatch

Transport = Callable[[Provider, dict[str, Any], bool, float], AsyncGenerator[dict[str, Any], None]]


@dataclass
class Breaker:
    failures: int = 0
    reopen_at: float = 0
    probing: bool = False

    def allow(self, now: float) -> bool:
        if self.reopen_at > now or self.probing:
            return False
        self.probing = self.failures >= 3
        return True

    def record(self, error: ProviderError | None) -> None:
        self.probing = False
        if error and error.retryable:
            self.failures += 1
            if self.failures >= 3:
                self.reopen_at = time.monotonic() + 30
        else:
            self.failures = 0
            self.reopen_at = 0


class ModelGateway:
    def __init__(
        self, engine: AsyncEngine, config: GatewayConfig, transport: Transport = dispatch
    ) -> None:
        self.engine = engine
        self.config = config
        self.transport = transport
        self.breakers = {name: Breaker() for name in config.providers}
        self.slots = asyncio.Semaphore(8)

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
        if self.slots.locked():
            raise ProviderError("gateway_busy")
        deadline = time.monotonic() + route.timeout_seconds
        last = ProviderError("unsupported_capability")
        async with self.slots:
            for name in route.candidates:
                if request.continuation and request.continuation.provider != name:
                    continue
                provider = self.config.providers[name]
                if request.classification == "local" and not provider.local:
                    raise ProviderError("egress_denied")
                if (
                    (streaming and not provider.streaming)
                    or (request.tools and not provider.tools)
                    or (request.output and not provider.structured)
                ):
                    continue
                body = build_request(provider, request, streaming)
                estimated = len(json.dumps(body, ensure_ascii=False).encode("utf-8")) + 64
                if estimated + request.max_output_tokens > provider.context_tokens:
                    last = ProviderError("context_limit")
                    continue
                if time.monotonic() >= deadline:
                    raise ProviderError("route_timeout")
                breaker = self.breakers[name]
                if not breaker.allow(time.monotonic()):
                    last = ProviderError("circuit_open")
                    continue
                try:
                    attempt = await reserve(
                        self.engine, scope, self.config, request, request_id, name, estimated
                    )
                except BaseException:
                    breaker.probing = False
                    raise
                decoder = Decoder(provider.family, streaming)
                start = time.monotonic()
                error: ProviderError | None = ProviderError("interrupted_response")
                visible = False
                try:
                    remaining = deadline - start
                    if remaining <= 0:
                        raise ProviderError("route_timeout", rejected=True)
                    source = self.transport(provider, body, streaming, remaining)
                    async with aclosing(source) as frames:
                        async for frame in frames:
                            delta = decoder.consume(frame)
                            if streaming and delta and not request.output:
                                visible = True
                                yield ModelEvent(type="delta", text=delta)
                    calls, structured = decoder.finish(request)
                    if (decoder.outputs or 0) > request.max_output_tokens or (
                        decoder.inputs or 0
                    ) + (decoder.outputs or 0) > provider.context_tokens:
                        raise ProviderError("usage_limit")
                    error = None
                except ProviderError as exc:
                    error = exc
                finally:
                    breaker.record(error)
                    # A cancelled client or process crash leaves the reservation held.
                    incoming, outgoing = decoder.inputs, decoder.outputs
                    if error and (
                        not decoder.complete
                        or error.code
                        in (
                            "invalid_usage",
                            "duplicate_completion",
                            "malformed_response",
                            "truncated_stream",
                        )
                    ):
                        incoming, outgoing = None, None
                    usage = await settle(
                        self.engine,
                        scope,
                        attempt,
                        provider,
                        incoming,
                        outgoing,
                        int((time.monotonic() - start) * 1000),
                        error,
                    )
                if error:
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
                result = ModelResult(
                    attempt_id=attempt,
                    provider=name,
                    model=provider.model,
                    text=decoder.text,
                    structured=structured,
                    tools=calls,
                    usage=usage,
                )
                yield ModelEvent(type="completed", result=result)
                return
        raise last
