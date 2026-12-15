"""Reservation and settlement in whole tokens and integer billionths of a US dollar."""

from decimal import Decimal
from uuid import uuid4

from agentos.models import BudgetSnapshot, ModelRequest, UsageAttempt, UsageReport
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from agentos_server.database import model_attempts as ledger
from agentos_server.database import workspaces
from agentos_server.providers.config import GatewayConfig, Provider, ProviderError
from agentos_server.scheduler import now_ms


async def budget_snapshot(db: AsyncConnection, scope: str, config: GatewayConfig) -> BudgetSnapshot:
    # Split whole dollars from the remainder so SQLite never sums large nanodollar
    # charges into a signed 64-bit accumulator beyond its range.
    unit = 1_000_000_000
    total = await db.execute(
        select(
            func.count(ledger.c.id),
            func.sum(ledger.c.charged_tokens),
            func.sum(ledger.c.charged_nanos // unit),
            func.sum(ledger.c.charged_nanos % unit),
            func.count(ledger.c.charged_nanos),
            func.count().filter(ledger.c.state == "reserved"),
            func.count().filter(ledger.c.state == "unknown"),
        ).where(ledger.c.workspace_id == scope)
    )
    calls, used, whole, remainder, priced, reserved, unknown = total.one()
    tokens = int(used or 0)
    amount = int(whole or 0) * unit + int(remainder or 0) if priced == calls else None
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
    if price is None and config.max_cost_nanos is not None:
        raise ProviderError("unpriced_route")
    # Reserve the full configured window, including room for tokenizer variance.
    tokens = candidate.context_tokens
    amount = price.cost(tokens, request.max_output_tokens) if price else None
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
        cost_usd=format(Decimal(cost).scaleb(-9), "f") if cost is not None else None,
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
