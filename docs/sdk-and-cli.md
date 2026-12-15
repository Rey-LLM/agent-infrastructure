# Python SDK and CLI reference

The `agentos-client` package provides typed synchronous (`AgentOSClient`) and asynchronous (`AsyncAgentOSClient`) HTTP clients plus the `agentos` CLI. Its only runtime dependency is Pydantic; installing it pulls in no server, database, frontend, or executor packages.

## Python SDK

Both `AgentOSClient` and `AsyncAgentOSClient` support context managers, local profile token discovery, RFC 9457 `AgentOSError` exceptions, and full v1 API parity:

```python
from agentos import AgentOSClient

with AgentOSClient.from_local_profile(port=8765) as client:
    rev = client.publish_workflow("release-review", spec_dict)
    run = client.submit_run("release-review", rev.revision)
    done = client.wait_for_run(run.id)
    replay = client.replay_run(done.id)
    metrics = client.get_metrics()
```

## Expanded CLI

Local runtime commands (`init`, `doctor`, `db migrate|backup|restore`, `serve`, `demo`, `mcp-serve`) dispatch through `agentos-server`. API commands connect to `--url` (default `http://127.0.0.1:8765`) using `--token` or `--data-dir`:

- `agentos workflows list|validate|publish|get`
- `agentos runs list|submit|get|events|steps|tools|cancel|checkpoints|replay|fork`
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
- `agentos models routes|budget|usage`
