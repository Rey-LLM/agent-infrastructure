"""Reservation and settlement in whole tokens and integer billionths of a US dollar."""

from decimal import Decimal
from uuid import uuid4

from agentos.models import ModelRequest, UsageAttempt, UsageReport
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from agentos_server.database import model_attempts as ledger
from agentos_server.database import workspaces
from agentos_server.providers.config import GatewayConfig, Provider, ProviderError
from agentos_server.scheduler import now_ms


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
        total = await db.execute(
            select(
                func.count(ledger.c.id),
                func.sum(ledger.c.charged_tokens),
                func.sum(ledger.c.charged_nanos),
                func.count(ledger.c.charged_nanos),
            ).where(ledger.c.workspace_id == scope)
        )
        calls, used, spent, priced = total.one()
        if calls >= config.max_calls or int(used or 0) + tokens > config.max_tokens:
            raise ProviderError("budget_exhausted")
        if config.max_cost_nanos is not None and (
            calls != priced or int(spent or 0) + (amount or 0) > config.max_cost_nanos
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
