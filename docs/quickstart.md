# Local API quick start

Install uv and run the commands from the repository root. The client and server must have matching versions. Use separate processes for the server and API client.

## Ubuntu

```bash
uv python install 3.12.16
uv sync --locked --all-packages --group dev
profile="$(mktemp -d)/profile"
printf 'Disposable profile %s\n' "$profile"
uv run --locked --all-packages agentos init --data-dir "$profile"
uv run --locked --all-packages agentos doctor --data-dir "$profile"
uv run --locked --all-packages agentos demo --data-dir "$profile"
uv run --locked --all-packages agentos serve --data-dir "$profile" --enable-ui
```

Open `http://127.0.0.1:8765/ui` and use the token from `local.token` in that profile. Keep it out of logs and shell history. With an existing profile, use the same directory for every command. The profile directory must be owner-only and regular profile files must be private. For Docker, use the [Compose guide](deployment.md).

## Windows PowerShell

Use a folder on a local ACL-capable fixed drive, with an existing parent. Passing no `--data-dir` selects `~/.agentos`.

```powershell
uv python install 3.12.16
uv sync --locked --all-packages --group dev
$profileDir = Join-Path $env:TEMP ('agentos-' + [guid]::NewGuid().ToString('N'))
Write-Output $profileDir
uv run --locked --all-packages agentos init --profile local --data-dir $profileDir --json
uv run --locked --all-packages agentos doctor --profile local --data-dir $profileDir --json
uv run --locked --all-packages agentos demo --profile local --data-dir $profileDir --json
uv run --locked --all-packages agentos serve --profile local --data-dir $profileDir --port 8765
```

From a second PowerShell, use the same profile directory. The first two requests are public on the loopback listener. The workspace request reads the private credential directly into a header.

```powershell
$profileDir = '<profile path printed in the first terminal>'
$base = 'http://127.0.0.1:8765'
Invoke-RestMethod "$base/health/ready"
Invoke-RestMethod "$base/api/v1/openapi.json" | Select-Object -ExpandProperty info
$headers = @{ Authorization = 'Bearer ' + (Get-Content (Join-Path $profileDir 'local.token') -Raw).Trim() }
Invoke-RestMethod "$base/api/v1/workspaces/local" -Headers $headers
Remove-Variable headers
```

The workspace response contains `id` equal to `local` and `name` equal to `Local`. Errors use RFC 9457 with `code` and `request_id`. An invalid credential returns 401. A valid credential gets 404 for every workspace beyond its scope. Use the literal loopback address and a matching browser origin if an Origin header is present.

Stop the server with Ctrl+C before upgrading. Run `agentos db migrate --profile local --data-dir <profile-directory>` through uv to apply the packaged head. Repeating init or migrate keeps the existing workspace and credential. The server stays closed when the schema is unready or the profile is already in use. Treat the local token and database as private files and keep the SQLite database on a local filesystem.

The CLI returns 0 on success, 2 for invalid arguments or an unavailable profile selection, 5 for setup or dependency failure, and 130 for a handled interrupt. A fresh `doctor --json` returns `init_required` without creating files.

## Inspect a demo run after restart

Run the demo before starting `serve`, or stop the server first. The demo opens a temporary loopback listener, submits the bundled release-review DAG over HTTP, and prints the run ID, four findings, and zero fixture cost. JSON output includes the persisted events. Run it twice to compare the same findings across different run IDs.

Once `serve` is running, read the result and its events with the same profile.

```powershell
$runId = '<run ID printed by the demo>'
$headers = @{ Authorization = 'Bearer ' + (Get-Content (Join-Path $profileDir 'local.token') -Raw).Trim() }
Invoke-RestMethod "$base/api/v1/runs/$runId" -Headers $headers
Invoke-RestMethod "$base/api/v1/runs/$runId/events" -Headers $headers
Remove-Variable headers
```

For direct API use, submit `workflow_id` and `revision` as JSON to `POST /api/v1/runs` with an `Idempotency-Key` header. A new request returns 202 and a Location header. Reuse the key with an equivalent submission to retrieve that run. A different submission with the same key returns 409. An active run can be cancelled through `POST /api/v1/runs/{run_id}/cancel`. A succeeded or failed run returns 409 for cancellation.

## Publish the example workflow

Run the following from the repository root while the local API is serving. Use the profile path printed during setup.

```powershell
$profileDir = '<profile path printed in the first terminal>'
$headers = @{ Authorization = 'Bearer ' + (Get-Content (Join-Path $profileDir 'local.token') -Raw).Trim() }
$revisions = 'http://127.0.0.1:8765/api/v1/workflows/release-review/revisions'
$workflow = (Resolve-Path 'packages/agentos-server/src/agentos_server/examples/release_review.json').Path
$published = Invoke-RestMethod -Uri $revisions -Method Post -ContentType 'application/json' -InFile $workflow -Headers $headers
Invoke-RestMethod -Uri "$revisions/$($published.revision)" -Headers $headers
Remove-Variable headers
```

The first publication returns 201 and a Location header. Repeating the same specification returns 200 and the same revision. Editing the specification produces a new immutable revision. Invalid graphs return RFC 9457 errors with a stable code such as `cyclic_workflow` or `model_budget`.

## Inspect node progress

Use the same bearer credential for `GET /api/v1/runs/{run_id}/steps`. It returns the ordered nodes with their results, errors, attempt numbers and epoch-millisecond timestamps. The events route includes step claims, retries, expirations and outcomes in commit order. The run can be `queued` or `running` before reaching a terminal state.

Validate a workflow without publishing by posting JSON or `application/yaml` to `/api/v1/workflows/{workflow_id}/validate`. The revision endpoint accepts the same formats. YAML aliases and explicit tags are disabled. Existing v1 workflow digests are stable when new fields have their defaults.

Nodes can use `depends_on` and an optional `when` of `always`, `all_present` or `any_missing`. A `transform` filters its input by `select` of `present` or `missing`. A `fan_out` bounds the number of findings passed to its dependents with `max_items`. Joins accept a `policy` of `fail_fast` or `collect`. A fixture agent can request `tools: ["read_notes"]` when the workflow sets a sufficient `max_tool_calls`. Approval nodes fail closed. See [job semantics](adr/0004-node-leases.md) for the transition rules and limits.
