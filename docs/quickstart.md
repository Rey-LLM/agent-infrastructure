# Local API quick start

The foundation is verified on Windows x64. Install uv and the repository's managed Python, then use the PowerShell example below from the checkout. Use a folder on a local ACL-capable fixed drive, with an existing parent. Passing no `--data-dir` selects `~/.agentos`.

```powershell
uv python install 3.12.16
uv sync --locked --all-packages --group dev
$profileDir = Join-Path $env:TEMP ('agentos-' + [guid]::NewGuid().ToString('N'))
Write-Output $profileDir
uv run --locked --all-packages agentos init --profile local --data-dir $profileDir --json
uv run --locked --all-packages agentos doctor --profile local --data-dir $profileDir --json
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

## Publish the example workflow

Run the following from the repository root while the local API is serving. Use the profile path printed during setup.

```powershell
$profileDir = '<profile path printed in the first terminal>'
$headers = @{ Authorization = 'Bearer ' + (Get-Content (Join-Path $profileDir 'local.token') -Raw).Trim() }
$revisions = 'http://127.0.0.1:8765/api/v1/workflows/release-review/revisions'
$workflow = (Resolve-Path 'examples/release-review/workflow.json').Path
$published = Invoke-RestMethod -Uri $revisions -Method Post -ContentType 'application/json' -InFile $workflow -Headers $headers
Invoke-RestMethod -Uri "$revisions/$($published.revision)" -Headers $headers
Remove-Variable headers
```

The first publication returns 201 and a Location header. Repeating the same specification returns 200 and the same revision. Editing the specification produces a new immutable revision. Invalid graphs return RFC 9457 errors with a stable code such as `cyclic_workflow` or `model_budget`. This milestone publishes and retrieves definitions. Run admission and execution are tracked in [DEVELOPMENT_STATUS.md](../DEVELOPMENT_STATUS.md).
