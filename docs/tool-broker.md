# Native tool broker

The local server supports two built-in fixture tools and opt-in [trusted read plugins](../examples/plugin/README.md). Start with the [authenticated local profile](quickstart.md). GET `/api/v1/tools` for names, versions, effect classes, enablement and manifest digests. The worker accepts one tool declaration per fixture agent. Only a workflow step with a valid lease can invoke a handler. The catalog and run inspection endpoints are read-only.

- `read_notes` returns the bundled release notes to the checklist agent.
- `mark_review` returns the same notes and records a local marker in SQL. It records the review invocation even if the subsequent model call fails. The marker has no external effect.

Start with `agentos serve --disable-fixture-tools` to deny both tools, including steps in previously queued work. The tool-free demo remains usable.

## Example

Publish this workflow as a new revision using the [workflow API](quickstart.md). Set `tool_revision` on the agent to the reviewed manifest digest to pin a specific version. Plugins require an explicit pin. For an unpinned native tool the broker selects the built-in version at first reservation and retains its digest on subsequent attempts.

```json
{
  "schema_version": 1,
  "nodes": [{
    "kind": "fixture_agent",
    "id": "review",
    "tools": ["mark_review"],
    "required_terms": ["migration"]
  }],
  "output": "review",
  "max_model_calls": 3,
  "max_tool_calls": 3
}
```

Submit the revision as a run. Inspect `GET /api/v1/runs/{run_id}/tools` for its operation history and `GET /api/v1/runs/{run_id}/steps` for individual attempts. The tool output digest identifies the response. The broker stores no response body or credential in the ledger.

## Transactions and recovery

1. Reserve model and tool calls and create a held intent in the same transaction. The logical operation ID covers workspace, run, node, tool name, manifest digest and empty arguments. Each retry has a separate attempt fence. Every reservation consumes budget, including denied dispatch.
2. Recheck lease, actor, workflow revision, declared tool, reservation and approved manifest. Commit the dispatch transition before invoking the handler. Only one worker can consume the held intent. A disabled or changed registration rejects the operation.
3. Invoke outside SQL with a two-second limit. Validate the bounded reply, recheck authorization and ownership, and atomically commit the receipt and optional marker. A successful step requires a reservation and any mandatory receipt. A retry after receipt commit uses the same operation ID, keeping a single marker.
4. Cancellation and lease expiry cancel held work and mark outstanding dispatched work unknown. Stale workers cannot finalize a receipt or write a marker. Only these reviewed, retry-safe fixture operations are supported.

The Model Gateway returns proposals to its caller. It has no route to invoke the broker. Arbitrary commands and approval-free external effects remain disabled in this profile.

## Scoped MCP client and server transports

Start the server with `--enable-mcp` and a private owner-only `mcp.json` in the profile directory to connect approved local `stdio` or loopback `streamable_http` (`http://127.0.0.1:<port>/...`) MCP servers using the official MCP SDK. Each tool entry must declare a `mcp_<name>` local alias, remote tool name, and pinned SHA-256 of the tool's name, description, and input schema. Workflows invoking `mcp_*` tools must pin the tool's manifest digest via `tool_revision`. The broker re-verifies the remote schema before every dispatch and denies changed or missing tools without invoking them.

Start the server with `--enable-mcp-server` to expose an authenticated, workspace-scoped, read-only Streamable HTTP MCP endpoint at `/mcp` behind the same Host, Origin, no-proxy, and bearer-token controls as the v1 API. Run `agentos mcp-serve --profile local` to expose the same read-only tools over stdio.

## Verification

Use `uv run --locked --all-packages pytest -m "mcp_tools and not requires_services"` and the [disposable PostgreSQL lane](../CONTRIBUTING.md). These tests cover native broker behavior, trusted plugin activation, and scoped MCP stdio and Streamable HTTP transports.
