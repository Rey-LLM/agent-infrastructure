"""Scoped MCP client transport with negotiated lifecycle and pinned schema validation."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Annotated, Any, Literal, TextIO
from urllib.parse import urlsplit

import httpx
import jsonschema  # type: ignore[import-untyped]
from agentos.models import StrictInput
from agentos.tools import McpServerSummary, McpToolManifest, ToolInput, ToolOutput
from agentos.workflows import McpToolName, ResourceId, RevisionId
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from pydantic import Field, model_validator

from agentos_server.broker import ToolRegistry, ToolSchemaDriftError
from agentos_server.profile import LOCAL_BIND, LocalProfile, LocalProfileError, _check_owned

REMOTE_TOOL = Annotated[str, Field(pattern=r"^[a-zA-Z0-9._:-]{1,64}$")]
ENV_VAR = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]
SECRET_ENV = Annotated[str, Field(pattern=r"^AGENTOS_KEY_[A-Z0-9_]{1,52}$")]


def mcp_schema_digest(name: str, description: str | None, input_schema: dict[str, Any]) -> str:
    """Compute a canonical SHA-256 digest of a discovered MCP tool definition."""
    payload = {
        "name": name,
        "description": description or "",
        "inputSchema": input_schema,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


class McpToolApproval(StrictInput):
    name: McpToolName
    remote_tool: REMOTE_TOOL
    schema_sha256: RevisionId


class McpServerConfig(StrictInput):
    name: ResourceId
    transport: Literal["stdio", "streamable_http"]
    command: Annotated[str, Field(min_length=1, max_length=512)] | None = None
    args: Annotated[tuple[str, ...], Field(max_length=32)] = ()
    cwd: Annotated[str, Field(min_length=1, max_length=512)] | None = None
    env_allowlist: Annotated[tuple[ENV_VAR, ...], Field(max_length=16)] = ()
    url: Annotated[str, Field(min_length=1, max_length=512)] | None = None
    secret_env: SECRET_ENV | None = None
    tools: Annotated[tuple[McpToolApproval, ...], Field(min_length=1, max_length=8)]

    @model_validator(mode="after")
    def _validate_transport(self) -> McpServerConfig:
        if self.transport == "stdio":
            if self.command is None or self.url is not None or self.secret_env is not None:
                raise ValueError("Stdio MCP servers require command and forbid url/secret_env")
        else:
            if (
                self.url is None
                or self.command is not None
                or self.args
                or self.cwd is not None
                or self.env_allowlist
            ):
                raise ValueError("Streamable HTTP MCP servers require url and forbid stdio fields")
            parts = urlsplit(self.url)
            if (
                parts.scheme != "http"
                or parts.hostname != LOCAL_BIND
                or parts.port is None
                or not (1 <= parts.port <= 65535)
                or parts.username is not None
                or parts.password is not None
                or parts.query
                or parts.fragment
                or not parts.path.startswith("/")
            ):
                raise ValueError("Streamable HTTP MCP endpoints must use literal 127.0.0.1:<port>")
        return self


class McpConfig(StrictInput):
    servers: Annotated[tuple[McpServerConfig, ...], Field(min_length=1, max_length=8)]


def load_mcp_config(profile: LocalProfile) -> McpConfig:
    path = profile.directory / "mcp.json"
    try:
        _check_owned(path)
        with path.open("rb") as file:
            raw = file.read(16385)
        if len(raw) > 16384:
            raise ValueError("MCP settings too large")
        config = McpConfig.model_validate_json(raw)
        if len({s.name for s in config.servers}) != len(config.servers):
            raise ValueError("Duplicate MCP server name")
        tool_names = [t.name for s in config.servers for t in s.tools]
        if len(set(tool_names)) != len(tool_names):
            raise ValueError("Duplicate MCP tool name")
        return config
    except Exception:
        raise LocalProfileError(
            "Check the private mcp.json file and approved MCP server definitions."
        ) from None


def _stdio_env(allowlist: tuple[str, ...]) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in allowlist:
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    if os.name == "nt":
        for key in ("SYSTEMROOT", "COMSPEC", "WINDIR"):
            value = os.environ.get(key)
            if value is not None:
                env.setdefault(key, value)
    return env


@contextmanager
def _devnull() -> Iterator[TextIO]:
    with open(os.devnull, "w", encoding="utf-8") as handle:
        yield handle


@asynccontextmanager
async def _open_session(server: McpServerConfig) -> AsyncIterator[ClientSession]:
    if server.transport == "stdio":
        assert server.command is not None
        params = StdioServerParameters(
            command=server.command,
            args=list(server.args),
            env=_stdio_env(server.env_allowlist),
            cwd=server.cwd,
        )
        with _devnull() as devnull:
            async with (
                stdio_client(params, errlog=devnull) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                init = await session.initialize()
                if init.capabilities.tools is None:
                    raise ValueError("MCP server does not advertise tools capability")
                yield session
    else:
        assert server.url is not None
        headers: dict[str, str] = {}
        if server.secret_env is not None:
            secret = os.environ.get(server.secret_env)
            if not secret:
                raise ConnectionError("Missing MCP bearer credential")
            headers["Authorization"] = f"Bearer {secret}"
        async with (
            httpx.AsyncClient(
                headers=headers,
                follow_redirects=False,
                trust_env=False,
                timeout=httpx.Timeout(5.0),
            ) as http_client,
            streamable_http_client(server.url, http_client=http_client) as (
                read_stream,
                write_stream,
                _,
            ),
            ClientSession(read_stream, write_stream) as session,
        ):
            init = await session.initialize()
            if init.capabilities.tools is None:
                raise ValueError("MCP server does not advertise tools capability")
            yield session


async def _discover_schemas(session: ClientSession) -> dict[str, tuple[str, dict[str, Any]]]:
    listed = await session.list_tools()
    return {
        tool.name: (
            mcp_schema_digest(tool.name, tool.description, tool.inputSchema),
            dict(tool.inputSchema),
        )
        for tool in listed.tools
    }


def _extract_notes(result: types.CallToolResult) -> ToolOutput:
    if result.isError:
        raise ValueError("MCP tool returned an error")
    parts: list[str] = []
    total_len = 0
    for block in result.content:
        if isinstance(block, types.TextContent):
            total_len += len(block.text)
            if total_len > 4096:
                raise ValueError("MCP tool output exceeds 4096 character limit")
            parts.append(block.text)
    if not parts:
        raise ValueError("MCP tool returned no text content")
    return ToolOutput(notes="\n".join(parts))


def _iter_leaves(exc: BaseException) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        leaves: list[BaseException] = []
        for sub in exc.exceptions:
            leaves.extend(_iter_leaves(sub))
        return leaves
    return [exc]


def _make_handler(
    server: McpServerConfig,
    approval: McpToolApproval,
    semaphore: asyncio.Semaphore,
) -> Any:
    async def invoke(arguments: ToolInput, operation_id: str) -> ToolOutput:
        payload = arguments.model_dump(mode="json")
        try:
            async with semaphore, _open_session(server) as session:
                schemas = await _discover_schemas(session)
                entry = schemas.get(approval.remote_tool)
                if entry is None or entry[0] != approval.schema_sha256:
                    raise ToolSchemaDriftError("MCP tool schema changed or disappeared")
                try:
                    jsonschema.validate(instance=payload, schema=entry[1])
                except jsonschema.ValidationError as exc:
                    raise ValueError("Arguments do not satisfy pinned MCP input schema") from exc
                result = await session.call_tool(approval.remote_tool, payload)
                return _extract_notes(result)
        except Exception as exc:
            leaves = _iter_leaves(exc)
            for leaf in leaves:
                if isinstance(leaf, ToolSchemaDriftError):
                    raise leaf from None
            for leaf in leaves:
                if isinstance(leaf, ValueError):
                    raise leaf from None
            for leaf in leaves:
                name = type(leaf).__name__
                if isinstance(
                    leaf, (TimeoutError, OSError, httpx.HTTPError, EOFError, BrokenPipeError)
                ) or any(
                    token in name
                    for token in ("Closed", "Broken", "Disconnect", "McpError", "StreamableHTTP")
                ):
                    raise ConnectionError("MCP transport disconnected") from None
            raise

    return invoke


async def activate_mcp(config: McpConfig, registry: ToolRegistry) -> list[McpToolManifest]:
    """Connect, negotiate MCP lifecycle, verify pinned schemas, and register approved tools."""
    pending: list[tuple[McpToolManifest, Any]] = []
    summaries: list[McpServerSummary] = []
    semaphore = asyncio.Semaphore(4)
    try:
        for server in sorted(config.servers, key=lambda item: item.name):
            for approval in server.tools:
                if approval.name in registry.manifests:
                    raise ValueError("Duplicate tool name")
            async with _open_session(server) as session:
                schemas = await _discover_schemas(session)
            server_tools: list[McpToolManifest] = []
            for approval in sorted(server.tools, key=lambda item: item.name):
                entry = schemas.get(approval.remote_tool)
                if entry is None or entry[0] != approval.schema_sha256:
                    raise ValueError("MCP tool missing or schema digest mismatch")
                meta = McpToolManifest(
                    name=approval.name,
                    server=server.name,
                    transport=server.transport,
                    remote_tool=approval.remote_tool,
                    schema_sha256=approval.schema_sha256,
                )
                pending.append((meta, _make_handler(server, approval, semaphore)))
                server_tools.append(meta)
            summaries.append(
                McpServerSummary(
                    name=server.name,
                    transport=server.transport,
                    enabled=True,
                    tools=server_tools,
                )
            )
    except Exception:
        raise LocalProfileError(
            "Check the private mcp.json file, server availability, and pinned tool schemas."
        ) from None

    for meta, handler in pending:
        registry.register_mcp(meta, handler)
    for summary in summaries:
        registry.register_mcp_server(summary)
    return [meta for meta, _ in pending]
