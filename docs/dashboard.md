# Local Web Dashboard and Visual DAG Editor

Start the local control plane UI explicitly with:

```console
uv run --locked --all-packages agentos serve --profile local --enable-ui --enable-artifacts
```

Open `http://127.0.0.1:8765/ui` in a local browser and paste the contents of `local.token` into the top connection bar.

## Features

- **Workspace Overview**: KPI cards (`/api/v1/metrics`), tool catalog (`/api/v1/tools`), pending approval badge, and recent runs feed.
- **Visual DAG Workflow Studio**: interactive drag-and-drop SVG DAG canvas with zoom controls, curved edges, preset templates (Release Review, Approval-Gated Publish, Memory Review, Conditional Branch), live Node Inspector drawer, published workflow library (`/api/v1/workflows`), validation, publication, and run execution.
- **Runs, Execution Graph & Offline Replay**: live status-colored execution DAG, step/attempt/event/tool tabs, durable checkpoints with one-click Fork, deterministic replay diff table, and proportional trace waterfall with OTLP JSON export.
- **Approvals & Artifacts Center**: filterable durable approval queue with reason entry and one-click Approve/Deny, plus SHA-256 verified artifact preview and copy.
- **Evaluations & Regression Studio**: interactive offline evaluation suite runner and side-by-side baseline vs candidate regression comparison.
- **Model Gateway, Schedules, Memory, Session State & Sandbox**: inspect gateway routes and budget progress bars, create interval or 5-field cron schedules with Run Now / Pause / Resume / Cancel, manage private memory and optimistic session state history, inspect MCP servers, and run safe sandbox policy dry-run checks.

## Security controls

- Disabled by default unless `--enable-ui` is passed.
- Zero external CDN assets; all HTML, CSS, and JS ship inside `agentos-server`.
- Enforces `Content-Security-Policy` (`default-src 'self'; script-src 'self'; frame-ancestors 'none'`), `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and loopback `Host`/`Origin` validation.
- Credentials are never embedded in UI assets or URLs.
