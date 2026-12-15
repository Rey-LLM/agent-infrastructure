"""Drain committed local fixture jobs independently of HTTP requests."""

import asyncio

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from agentos_server.diagnostics import emit
from agentos_server.run_repository import process_fixture


async def work_fixtures(engine: AsyncEngine, stop: asyncio.Event) -> None:
    while not stop.is_set():
        delay = 0.25
        try:
            async with engine.begin() as connection:
                completed = await process_fixture(connection)
            if completed:
                await asyncio.sleep(0)
                continue
        except SQLAlchemyError:
            emit("database_unavailable")
            delay = 1
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
