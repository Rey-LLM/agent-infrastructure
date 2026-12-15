# Python SDK and CLI reference

The `agentos-client` package provides typed synchronous (`AgentOSClient`) and asynchronous (`AsyncAgentOSClient`) HTTP clients plus the `agentos` CLI. Its only runtime dependency is Pydantic; installing it pulls in no server, database, frontend, or executor packages.

## Python SDK

```python
from agentos import AgentOSClient

client = AgentOSClient.from_local_profile(port=8765)
rev = client.publish_workflow("release-review", spec_dict)
run = client.submit_run("release-review", rev.revision)
done = client.wait_for_run(run.id)
replay = client.replay_run(done.id)
metrics = client.get_metrics()
```

All HTTP errors raise `AgentOSError` carrying RFC 9457 `status`, `code`, `title`, and `request_id`.

## Expanded CLI

Local runtime commands (`init`, `doctor`, `db migrate`, `serve`, `demo`, `mcp-serve`) dispatch through `agentos-server`. API commands connect to any `--url` (default `http://127.0.0.1:8765`) using `--token` or `--data-dir`:

- `agentos workflows validate|publish|get`
- `agentos runs submit|get|events|steps|tools|cancel|checkpoints|replay|fork`
- `agentos tools list`
- `agentos approvals list|approve|deny`
- `agentos artifacts list|get`
- `agentos memory add|search`
- `agentos evals run|list|compare`
- `agentos traces list|otlp`
- `agentos metrics`
- `agentos schedules create|list|pause|resume|cancel`
