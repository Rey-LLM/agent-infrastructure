"""Scoped read-only MCP server over stdio and authenticated loopback Streamable HTTP."""

from __future__ import annotations

import json
from typing import Any

from agentos.memory import MemoryQuery
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from sqlalchemy.ext.asyncio import AsyncEngine

from agentos_server.broker import ToolRegistry
from agentos_server.fixture import RELEASE_NOTES
from agentos_server.memory import MemoryStore

EMPTY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}
MEMORY_SEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": 256},
        "limit": {"type": "integer", "minimum": 1, "maximum": 10},
    },
    "required": ["query"],
    "additionalProperties": False,
}


def create_mcp_server(
    engine: AsyncEngine,
    registry: ToolRegistry,
    workspace_id: str,
    actor_id: str,
) -> Server[Any, Any]:
    """Construct a workspace-scoped read-only MCP server."""
    server: Server[Any, Any] = Server("agentos-local", version="1")

    @server.list_tools()  # type: ignore[untyped-decorator,no-untyped-call]
    async def handle_list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name="read_notes",
                description="Read bundled release notes for the local workspace.",
                inputSchema=EMPTY_SCHEMA,
            ),
            types.Tool(
                name="list_tools",
                description="Inspect the workspace tool catalog metadata.",
                inputSchema=EMPTY_SCHEMA,
            ),
            types.Tool(
                name="search_memory",
                description="Search private lexical memory records for the authenticated actor.",
                inputSchema=MEMORY_SEARCH_SCHEMA,
            ),
        ]

    @server.call_tool()  # type: ignore[untyped-decorator]
    async def handle_call_tool(
        name: str, arguments: dict[str, Any] | None
    ) -> list[types.TextContent]:
        args = arguments or {}
        if name == "read_notes":
            if args:
                raise ValueError("read_notes takes no arguments")
            return [types.TextContent(type="text", text=RELEASE_NOTES)]
        if name == "list_tools":
            if args:
                raise ValueError("list_tools takes no arguments")
            items = [item.model_dump(mode="json") for item in registry.catalog()]
            return [types.TextContent(type="text", text=json.dumps(items, ensure_ascii=True))]
        if name == "search_memory":
            query_text = args.get("query")
            limit = args.get("limit", 5)
            if not isinstance(query_text, str) or not isinstance(limit, int):
                raise ValueError("Invalid search_memory arguments")
            query = MemoryQuery(query=query_text, limit=limit)
            async with engine.connect() as db:
                hits = await MemoryStore(db, workspace_id, actor_id).lexical(query)
            payload = [
                {"id": item.id, "source": item.source, "content": item.content} for item in hits
            ]
            return [types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=True))]
        raise ValueError(f"Unknown tool: {name}")

    return server


def create_streamable_http_manager(
    engine: AsyncEngine,
    registry: ToolRegistry,
    workspace_id: str,
    actor_id: str,
) -> StreamableHTTPSessionManager:
    mcp_app = create_mcp_server(engine, registry, workspace_id, actor_id)
    return StreamableHTTPSessionManager(
        app=mcp_app,
        json_response=True,
        stateless=True,
    )


async def serve_stdio(
    engine: AsyncEngine,
    registry: ToolRegistry,
    workspace_id: str,
    actor_id: str,
) -> None:
    mcp_app = create_mcp_server(engine, registry, workspace_id, actor_id)
    async with stdio_server() as (read_stream, write_stream):
        await mcp_app.run(read_stream, write_stream, mcp_app.create_initialization_options())
