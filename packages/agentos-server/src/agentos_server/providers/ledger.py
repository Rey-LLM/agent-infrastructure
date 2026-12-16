"""Reservation, settlement, and analytics in whole tokens and integer nanodollars."""

from decimal import Decimal
from uuid import uuid4

from agentos.models import (
    BudgetSnapshot,
    GatewayAnalytics,
    ModelRequest,
    ProviderAnalytics,
    RouteAnalytics,
    UsageAttempt,
    UsageReport,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from agentos_server.database import model_attempts as ledger
from agentos_server.database import workspaces
from agentos_server.providers.config import GatewayConfig, Provider, ProviderError
from agentos_server.scheduler import now_ms

UNIT = 1_000_000_000


def _format_usd(nanos: int | None) -> str | None:
    if nanos is None:
        return None
    return format(Decimal(nanos).scaleb(-9), "f")


async def budget_snapshot(db: AsyncConnection, scope: str, config: GatewayConfig) -> BudgetSnapshot:
    # Split whole dollars from the remainder so SQLite never sums large nanodollar
    # charges into a signed 64-bit accumulator beyond its range.
    total = await db.execute(
        select(
            func.count(ledger.c.id),
            func.sum(ledger.c.charged_tokens),
            func.sum(ledger.c.charged_nanos // UNIT),
            func.sum(ledger.c.charged_nanos % UNIT),
            func.count(ledger.c.charged_nanos),
            func.count().filter(ledger.c.state == "reserved"),
            func.count().filter(ledger.c.state == "unknown"),
        ).where(ledger.c.workspace_id == scope)
    )
    calls, used, whole, remainder, priced, reserved, unknown = total.one()
    tokens = int(used or 0)
    amount = int(whole or 0) * UNIT + int(remainder or 0) if priced == calls else None
    cap = config.max_cost_nanos
    return BudgetSnapshot(
        charged_calls=calls,
        charged_tokens=tokens,
        charged_nanos=amount,
        reserved_calls=reserved,
        unknown_calls=unknown,
        remaining_calls=max(0, config.max_calls - calls),
        remaining_tokens=max(0, config.max_tokens - tokens),
        remaining_nanos=None if cap is None or amount is None else max(0, cap - amount),
        cost_capped=cap is not None,
    )


async def reserve(
    engine: AsyncEngine,
    scope: str,
    config: GatewayConfig,
    request: ModelRequest,
    request_id: str,
    name: str,
    estimated: int,
) -> str:
    candidate = config.providers[name]
    price = candidate.price
    if price is None and (config.max_cost_nanos is not None or request.max_cost_nanos is not None):
        raise ProviderError("unpriced_route")
    # Reserve the full configured window, including room for tokenizer variance.
    tokens = candidate.context_tokens
    amount = price.cost(tokens, request.max_output_tokens) if price else None
    if request.max_cost_nanos is not None and (amount is None or amount > request.max_cost_nanos):
        raise ProviderError("budget_exhausted")
    async with engine.begin() as db:
        locked = await db.scalar(
            select(workspaces.c.id).where(workspaces.c.id == scope).with_for_update()
        )
        if locked is None:
            raise ProviderError("workspace_denied")
        balance = await budget_snapshot(db, scope, config)
        if not balance.remaining_calls or tokens > balance.remaining_tokens:
            raise ProviderError("budget_exhausted")
        if balance.cost_capped and (
            balance.remaining_nanos is None or amount is None or amount > balance.remaining_nanos
        ):
            raise ProviderError("budget_exhausted")
        attempt = uuid4().hex
        await db.execute(
            ledger.insert().values(
                id=attempt,
                workspace_id=scope,
                request_id=request_id,
                route=request.route,
                provider=name,
                model=candidate.model,
                classification=request.classification,
                price_version=price.version if price else None,
                state="reserved",
                created_at=await now_ms(db),
                estimated_input=estimated,
                reserved_output=request.max_output_tokens,
                charged_tokens=tokens,
                charged_nanos=amount,
            )
        )
        return attempt


async def settle(
    engine: AsyncEngine,
    scope: str,
    attempt: str,
    candidate: Provider,
    inputs: int | None,
    outputs: int | None,
    elapsed: int,
    error: ProviderError | None,
) -> UsageReport:
    price = candidate.price
    if error and error.rejected:
        inputs, outputs = 0, 0
    known = inputs is not None and outputs is not None
    cost = price.cost(inputs or 0, outputs or 0) if price and known else None
    if error and error.rejected:
        cost = 0
    changes = {
        "state": ("failed" if error else "settled") if known else "unknown",
        "reason": error.code if error else None,
        "input_tokens": inputs,
        "output_tokens": outputs,
        "elapsed_ms": elapsed,
    }
    if known:
        changes.update(charged_tokens=(inputs or 0) + (outputs or 0), charged_nanos=cost)
    async with engine.begin() as db:
        await db.execute(
            ledger.update()
            .where(
                ledger.c.workspace_id == scope, ledger.c.id == attempt, ledger.c.state == "reserved"
            )
            .values(**changes)
        )
    return UsageReport(
        input_tokens=inputs,
        output_tokens=outputs,
        cost_usd=_format_usd(cost),
        price_version=price.version if price else None,
    )


async def inspect_usage(engine: AsyncEngine, scope: str, request_id: str) -> list[UsageAttempt]:
    async with engine.connect() as db:
        rows = await db.execute(
            select(ledger)
            .where(ledger.c.workspace_id == scope, ledger.c.request_id == request_id)
            .order_by(ledger.c.created_at, ledger.c.id)
        )
        return [UsageAttempt.model_validate(row) for row in rows.mappings()]


async def gateway_analytics(db: AsyncConnection, scope: str) -> GatewayAnalytics:
    """Compute workspace-scoped cost, token, rate-limit, and fallback analytics from SQL ledger."""
    provider_rows = (
        await db.execute(
            select(
                ledger.c.provider,
                ledger.c.model,
                func.count(ledger.c.id),
                func.count().filter(ledger.c.state == "settled"),
                func.count().filter(ledger.c.state == "failed"),
                func.count().filter(ledger.c.state == "unknown"),
                func.count().filter(ledger.c.reason == "rate_limited"),
                func.coalesce(func.sum(ledger.c.charged_tokens), 0),
                func.sum(ledger.c.charged_nanos // UNIT),
                func.sum(ledger.c.charged_nanos % UNIT),
                func.count(ledger.c.charged_nanos),
                func.avg(ledger.c.elapsed_ms).filter(ledger.c.elapsed_ms.is_not(None)),
            )
            .where(ledger.c.workspace_id == scope)
            .group_by(ledger.c.provider, ledger.c.model)
            .order_by(ledger.c.provider, ledger.c.model)
        )
    ).all()

    by_provider: list[ProviderAnalytics] = []
    total_attempts = 0
    settled_attempts = 0
    failed_attempts = 0
    unknown_attempts = 0
    rate_limited_attempts = 0
    total_tokens = 0
    all_priced = True
    total_nanos = 0

    for row in provider_rows:
        (
            prov,
            model,
            attempts_cnt,
            settled_cnt,
            failed_cnt,
            unknown_cnt,
            rl_cnt,
            tok_sum,
            whole,
            rem,
            priced_cnt,
            avg_ms,
        ) = row
        attempts_i = int(attempts_cnt or 0)
        priced_i = int(priced_cnt or 0)
        nanos = int(whole or 0) * UNIT + int(rem or 0) if priced_i == attempts_i else None
        if nanos is None:
            all_priced = False
        else:
            total_nanos += nanos
        total_attempts += attempts_i
        settled_attempts += int(settled_cnt or 0)
        failed_attempts += int(failed_cnt or 0)
        unknown_attempts += int(unknown_cnt or 0)
        rate_limited_attempts += int(rl_cnt or 0)
        total_tokens += int(tok_sum or 0)
        by_provider.append(
            ProviderAnalytics(
                provider=str(prov),
                model=str(model),
                total_attempts=attempts_i,
                settled_attempts=int(settled_cnt or 0),
                failed_attempts=int(failed_cnt or 0),
                unknown_attempts=int(unknown_cnt or 0),
                rate_limited_attempts=int(rl_cnt or 0),
                total_tokens=int(tok_sum or 0),
                charged_nanos=nanos,
                cost_usd=_format_usd(nanos),
                avg_elapsed_ms=round(float(avg_ms), 2) if avg_ms is not None else None,
            )
        )

    req_subq = (
        select(
            ledger.c.route.label("route"),
            ledger.c.request_id.label("request_id"),
            func.count(ledger.c.id).label("attempts"),
            func.coalesce(func.sum(ledger.c.charged_tokens), 0).label("tokens"),
            func.sum(ledger.c.charged_nanos // UNIT).label("whole"),
            func.sum(ledger.c.charged_nanos % UNIT).label("rem"),
            func.count(ledger.c.charged_nanos).label("priced"),
        )
        .where(ledger.c.workspace_id == scope)
        .group_by(ledger.c.route, ledger.c.request_id)
        .subquery()
    )
    route_rows = (
        await db.execute(
            select(
                req_subq.c.route,
                func.count(req_subq.c.request_id),
                func.count().filter(req_subq.c.attempts > 1),
                func.coalesce(func.sum(req_subq.c.attempts), 0),
                func.coalesce(func.sum(req_subq.c.tokens), 0),
                func.sum(req_subq.c.whole),
                func.sum(req_subq.c.rem),
                func.coalesce(func.sum(req_subq.c.priced), 0),
            )
            .group_by(req_subq.c.route)
            .order_by(req_subq.c.route)
        )
    ).all()

    by_route: list[RouteAnalytics] = []
    total_requests = 0
    fallback_requests = 0
    for route_name, req_cnt, fb_cnt, att_sum, tok_sum, whole, rem, priced_sum in route_rows:
        reqs_i = int(req_cnt or 0)
        fb_i = int(fb_cnt or 0)
        att_i = int(att_sum or 0)
        priced_i = int(priced_sum or 0)
        nanos = int(whole or 0) * UNIT + int(rem or 0) if priced_i == att_i else None
        total_requests += reqs_i
        fallback_requests += fb_i
        by_route.append(
            RouteAnalytics(
                route=str(route_name),
                total_requests=reqs_i,
                fallback_requests=fb_i,
                total_attempts=att_i,
                total_tokens=int(tok_sum or 0),
                charged_nanos=nanos,
            )
        )

    final_nanos = total_nanos if all_priced else None
    return GatewayAnalytics(
        workspace_id=scope,
        total_requests=total_requests,
        total_attempts=total_attempts,
        settled_attempts=settled_attempts,
        failed_attempts=failed_attempts,
        unknown_attempts=unknown_attempts,
        rate_limited_attempts=rate_limited_attempts,
        fallback_requests=fallback_requests,
        total_tokens=total_tokens,
        charged_nanos=final_nanos,
        cost_usd=_format_usd(final_nanos),
        by_provider=tuple(by_provider),
        by_route=tuple(by_route),
    )
