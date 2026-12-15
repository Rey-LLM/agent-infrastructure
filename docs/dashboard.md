# Local Web Dashboard and Visual DAG Editor

Start the local control plane UI explicitly with:

```console
uv run --locked --all-packages agentos serve --profile local --enable-ui --enable-artifacts
```

Open `http://127.0.0.1:8765/ui` in a local browser and paste the contents of `local.token` into the top connection bar.

## Features

- **Workspace Overview**: live metrics (`/api/v1/metrics`), tool catalog (`/api/v1/tools`), and sandbox policy status (`/api/v1/sandbox/status`).
- **Visual DAG Workflow Editor**: interactive SVG DAG graph synced with the workflow JSON specification, node templates (`fixture_agent`, durable `approval`, `join`), validation, publication, and run submission.
- **Runs, Checkpoints & Offline Replay**: inspect runs (`/api/v1/runs`), step attempts, checkpoints, cancel active runs, and run deterministic zero-side-effect replay.
- **Approvals & Artifacts**: approve or deny pending durable approvals and inspect published SHA-256 workspace artifacts.
- **Evaluations, Traces, Schedules & Memory**: view evaluation runs, structured trace spans, recurring schedules, and search private lexical memory.

## Security controls

- Disabled by default unless `--enable-ui` is passed.
- Zero external CDN assets; all HTML, CSS, and JS ship inside `agentos-server`.
- Enforces `Content-Security-Policy` (`default-src 'self'; script-src 'self'; frame-ancestors 'none'`), `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and loopback `Host`/`Origin` validation.
- Credentials are never embedded in UI assets or URLs.
