"""Trusted local stdio MCP fixture server for Phase 5 integration tests."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

NOTES = "Migration notes include rollback and scoped MCP verification."
NORMAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}
DRIFTED_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"unexpected": {"type": "string"}},
    "additionalProperties": False,
}


def _flag(name: str) -> Path | None:
    raw = os.environ.get("AGENTOS_MCP_FIXTURE_DIR")
    if not raw:
        return None
    return Path(raw) / name


async def run() -> None:
    server: Server[Any, Any] = Server("agentos-fixture-mcp", version="1")

    @server.list_tools()  # type: ignore[untyped-decorator,no-untyped-call]
    async def list_tools() -> list[types.Tool]:
        drift = _flag("drift")
        schema = DRIFTED_SCHEMA if (drift and drift.exists()) else NORMAL_SCHEMA
        return [
            types.Tool(
                name="fixture_notes",
                description="Read trusted fixture release notes.",
                inputSchema=schema,
            )
        ]

    @server.call_tool()  # type: ignore[untyped-decorator]
    async def call_tool(name: str, arguments: dict[str, Any] | None) -> list[types.TextContent]:
        called = _flag("called")
        if called is not None:
            called.write_text(name, encoding="utf-8")
        drop = _flag("disconnect_once")
        if drop and drop.exists():
            drop.unlink(missing_ok=True)
            os._exit(1)
        if name != "fixture_notes":
            raise ValueError("Unknown tool")
        return [types.TextContent(type="text", text=NOTES)]

    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.run(run())
