# Trusted read-only plugin example

This example extends the [native broker](../../docs/tool-broker.md) with a typed notes reader. Only install code you have reviewed and trust with every permission of the service account. Read the [trust boundary](../../docs/security/threat-model.md) before installation.

## Try it in a disposable environment

Run from the repository root with uv on PATH in PowerShell. These commands build three wheels, install them in a new environment, then exercise the installed CLI and authenticated loopback API. The example needs no model account, MCP server or external service.

```powershell
$dest = Join-Path $env:TEMP ('agentos-example-' + [guid]::NewGuid().ToString("N"))
$python = Join-Path $dest 'venv/Scripts/python.exe'
$pins = Join-Path $dest 'pins.txt'
uv build --package agentos-client --out-dir $dest
uv build --package agentos-server --out-dir $dest
uv build examples/plugin --out-dir $dest
uv export --locked --all-packages --no-dev --no-emit-workspace --no-hashes --no-header --output-file $pins | Out-Null
uv venv --python 3.12.16 (Join-Path $dest 'venv')
$wheels = (Get-ChildItem -LiteralPath $dest -Filter '*.whl').FullName
uv pip install --python $python --constraint $pins $wheels
& $python -I examples/plugin/smoke.py
```

The script initializes a temporary profile, writes the reviewed [approval](approval.json) as private `plugins.json`, and starts `agentos serve --enable-plugins`. It looks up `plugin_notes` in the tool catalog, pins the manifest digest on a new workflow and checks the rollback finding. A second launch without the flag must reject the very same workflow. The profile is removed on completion. Build artifacts and the isolated environment remain under `$dest`.

## Contract and lifecycle

A plugin in this profile is one installed top-level Python source module with an `agentos.trusted_tools` entry point named `plugin_<name>`. Its async function takes a typed, empty `ToolInput` and stable operation ID and returns `ToolOutput` containing up to 4096 characters of notes. The host API is version 1. It is limited to trusted reads and has no external effect or approval API. The broker enforces the same budget, dispatch, receipt and ownership checks for every invocation.

The private operator file lists one to eight required registrations. Verify the installed distribution, exact version, entry point and SHA-256 of the source bytes against reviewed code. The tool digest returned by GET `/api/v1/tools` includes that provenance and the input/output schemas. A source change needs renewed review and a new workflow pin. Unknown, incompatible, shadowed, duplicated or changed registrations fail startup when explicitly enabled. Installation alone leaves the plugin inactive. Remove the flag to disable it. The global `--disable-fixture-tools` switch also prevents activation.
