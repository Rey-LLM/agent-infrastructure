# Python SDK and CLI reference

The `agentos-client` package provides typed synchronous (`AgentOSClient`) and asynchronous (`AsyncAgentOSClient`) HTTP clients plus the `agentos` CLI. Its only runtime dependency is Pydantic; installing it pulls in no server, database, frontend, or executor packages.

## Python SDK

Both `AgentOSClient` and `AsyncAgentOSClient` support context managers, local profile token discovery, RFC 9457 `AgentOSError` exceptions, and full v1 API parity:

```python
from agentos import AgentOSClient

spec_dict = {
    "schema_version": 1,
    "max_model_calls": 1,
    "output": "review",
    "nodes": [{"kind": "fixture_agent", "id": "review", "required_terms": ["rollback"]}],
}
with AgentOSClient.from_local_profile(port=8765) as client:
    rev = client.publish_workflow("release-review", spec_dict)
    run = client.submit_run("release-review", rev.revision)
    done = client.wait_for_run(run.id)
    replay = client.replay_run(done.id)
    print(done.status, replay.comparison, client.get_metrics().runs_total)
```

## Expanded CLI

Local runtime commands (`init`, `doctor`, `db migrate|backup|restore`, `serve`, `demo`, `mcp-serve`) dispatch through `agentos-server`. API commands connect to `--url` (default `http://127.0.0.1:8765`) with the profile in `--data-dir` or the default `~/.agentos` directory. Token discovery is limited to `http://127.0.0.1` at a selected port, with no path prefix. For a hosted URL use `--token-stdin` and pipe a short-lived token from a trusted credential manager. `--token` remains available but is visible in command history and process listings. The SDK requires HTTPS for credentials sent outside numeric loopback.

Available commands include

- `agentos workflows list|validate|publish|get|export|import`
- `agentos templates list`
- `agentos runs list|submit|get|events|steps|tools|cancel|checkpoints|replay|diagnose|flight-recorder|fork`
- `agentos tools list` and `agentos mcp list`
- `agentos approvals list|approve|deny`
- `agentos artifacts list|get`
- `agentos memory list|add|search|delete|index-status|rebuild`
- `agentos state get|history|patch`
- `agentos evals run|list|compare`
- `agentos traces list|otlp`
- `agentos metrics`
- `agentos schedules create (--interval N | --cron EXPR)|list|pause|resume|cancel|trigger`
- `agentos sandbox status|policy|check`
- `agentos models routes|budget|usage|explain|health|discover|analytics|presets|estimate`
