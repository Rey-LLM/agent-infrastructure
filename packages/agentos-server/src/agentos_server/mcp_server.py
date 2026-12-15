"""Scoped read-only MCP server over stdio and authenticated loopback Streamable HTTP."""

from __future__ import annotations

import json
import re
from typing import Any

from agentos.memory import MemoryQuery
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import AnyUrl
from sqlalchemy.ext.asyncio import AsyncEngine

from agentos_server.broker import ToolRegistry
from agentos_server.fixture import RELEASE_NOTES
from agentos_server.memory import MemoryStore
from agentos_server.observability import collect_metrics
from agentos_server.run_repository import RunRepository
from agentos_server.security import ApprovalRepository
from agentos_server.workflow_repository import WorkflowRepository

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
RUN_ID_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"run_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}},
    "required": ["run_id"],
    "additionalProperties": False,
}
LIMIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50}},
    "additionalProperties": False,
}


def create_mcp_server(
    engine: AsyncEngine,
    registry: ToolRegistry,
    workspace_id: str,
    actor_id: str,
) -> Server[Any, Any]:
    """Construct a workspace-scoped read-only MCP server with tools, resources, and prompts."""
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
            types.Tool(
                name="list_workflows",
                description="List published immutable workflow revisions in the workspace.",
                inputSchema=LIMIT_SCHEMA,
            ),
            types.Tool(
                name="list_runs",
                description="List recent workflow runs in the workspace.",
                inputSchema=LIMIT_SCHEMA,
            ),
            types.Tool(
                name="get_run",
                description="Inspect a single workspace run by its 32-hex run_id.",
                inputSchema=RUN_ID_SCHEMA,
            ),
            types.Tool(
                name="list_approvals",
                description="List durable approval requests in the workspace.",
                inputSchema=EMPTY_SCHEMA,
            ),
            types.Tool(
                name="get_metrics",
                description="Read workspace observability metrics snapshot.",
                inputSchema=EMPTY_SCHEMA,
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
        if name == "list_workflows":
            limit = args.get("limit", 20)
            if not isinstance(limit, int) or not 1 <= limit <= 50:
                raise ValueError("Invalid limit")
            async with engine.connect() as db:
                wfs = await WorkflowRepository(db, workspace_id).list_revisions(limit=limit)
            return [
                types.TextContent(
                    type="text",
                    text=json.dumps([w.model_dump(mode="json") for w in wfs], ensure_ascii=True),
                )
            ]
        if name == "list_runs":
            limit = args.get("limit", 20)
            if not isinstance(limit, int) or not 1 <= limit <= 50:
                raise ValueError("Invalid limit")
            async with engine.connect() as db:
                run_list = await RunRepository(db, workspace_id).list_runs(limit=limit)
            return [
                types.TextContent(
                    type="text",
                    text=json.dumps(
                        [r.model_dump(mode="json") for r in run_list], ensure_ascii=True
                    ),
                )
            ]
        if name == "get_run":
            run_id = args.get("run_id")
            if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
                raise ValueError("Invalid run_id")
            async with engine.connect() as db:
                view = await RunRepository(db, workspace_id).get(run_id)
            if view is None:
                raise ValueError("Run not found")
            return [types.TextContent(type="text", text=view.model_dump_json())]
        if name == "list_approvals":
            if args:
                raise ValueError("list_approvals takes no arguments")
            async with engine.connect() as db:
                apprs = await ApprovalRepository(db, workspace_id).list()
            return [
                types.TextContent(
                    type="text",
                    text=json.dumps([a.model_dump(mode="json") for a in apprs], ensure_ascii=True),
                )
            ]
        if name == "get_metrics":
            if args:
                raise ValueError("get_metrics takes no arguments")
            async with engine.connect() as db:
                metrics = await collect_metrics(db, workspace_id)
            return [types.TextContent(type="text", text=metrics.model_dump_json())]
        raise ValueError(f"Unknown tool: {name}")

    @server.list_resources()  # type: ignore[untyped-decorator,no-untyped-call]
    async def handle_list_resources() -> list[types.Resource]:
        return [
            types.Resource(
                uri=AnyUrl("agentos://workspace/metrics"),
                name="Workspace Metrics",
                description="Live workspace analytics snapshot.",
                mimeType="application/json",
            ),
            types.Resource(
                uri=AnyUrl("agentos://workspace/tools"),
                name="Tool Catalog",
                description="Enabled native, plugin, and MCP tool manifests.",
                mimeType="application/json",
            ),
            types.Resource(
                uri=AnyUrl("agentos://workspace/workflows"),
                name="Published Workflows",
                description="Published immutable workflow revisions in this workspace.",
                mimeType="application/json",
            ),
        ]

    @server.read_resource()  # type: ignore[untyped-decorator,no-untyped-call]
    async def handle_read_resource(uri: AnyUrl) -> str:
        target = str(uri)
        if target == "agentos://workspace/metrics":
            async with engine.connect() as db:
                return (await collect_metrics(db, workspace_id)).model_dump_json()
        if target == "agentos://workspace/tools":
            return json.dumps([t.model_dump(mode="json") for t in registry.catalog()])
        if target == "agentos://workspace/workflows":
            async with engine.connect() as db:
                wfs = await WorkflowRepository(db, workspace_id).list_revisions(limit=50)
            return json.dumps([w.model_dump(mode="json") for w in wfs])
        raise ValueError(f"Unknown resource URI: {target}")

    @server.list_prompts()  # type: ignore[untyped-decorator,no-untyped-call]
    async def handle_list_prompts() -> list[types.Prompt]:
        return [
            types.Prompt(
                name="release_review_checklist",
                description="Structured release-review prompt using AgentOS workspace tools.",
                arguments=[
                    types.PromptArgument(
                        name="release_name",
                        description="Optional release identifier",
                        required=False,
                    )
                ],
            )
        ]

    @server.get_prompt()  # type: ignore[untyped-decorator,no-untyped-call]
    async def handle_get_prompt(
        name: str, arguments: dict[str, str] | None
    ) -> types.GetPromptResult:
        if name != "release_review_checklist":
            raise ValueError(f"Unknown prompt: {name}")
        release = (arguments or {}).get("release_name", "current")
        return types.GetPromptResult(
            description=f"Release review checklist for {release}",
            messages=[
                types.PromptMessage(
                    role="user",
                    content=types.TextContent(
                        type="text",
                        text=(
                            f"Review release '{release}' by inspecting read_notes, verifying "
                            "migration, rollback, compatibility, and known issues, and checking "
                            "list_approvals before publishing any workspace artifact."
                        ),
                    ),
                )
            ],
        )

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
