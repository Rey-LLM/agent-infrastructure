# Local Web Dashboard and Visual DAG Editor

Start the local control plane UI explicitly with:

```console
uv run --locked --all-packages agentos serve --profile local --enable-ui --enable-artifacts
```

Open `http://127.0.0.1:8765/ui` in a local browser and paste the contents of `local.token` into the top connection bar.

## Review a change locally

1. Initialize a new profile using the [quick start](quickstart.md). The server above explicitly enables artifact writes. Keep the local token private and disconnect before sharing a screen. A failed sign-in also clears the token field.
2. Choose **Open studio**, leave **Release Review** selected, then **Validate** and **Publish & Run**. Use Enter or Space on a graph node to edit it with the keyboard. Moving a node changes the display only.
3. Check the three attempts. The inspector follows a new run for up to 15 one-second polls. Use Refresh Runs or enable five-second auto-refresh for longer work. Attempt times use UTC. A fence identifies the claim within a step, including resumes after an approval.
4. Choose **Offline Replay** on a terminal run. A match compares the available recorded results. An incomplete comparison explains which input was unavailable, for example private memory. **Fork Run** starts live work after confirmation and may request fresh approvals.
5. Load the approval template, set a new workflow ID and run it. Follow **Review approval**, check the run ID and action, and approve. Refresh the artifact list after the publisher finishes and open **View**. Repeat with **Deny** and confirm that the run fails without a second artifact. The failed row in the screenshot comes from this deliberate denial.

![Local execution overview with three completed runs and one denied publication](images/dashboard.png)

![Approval workflow in the visual editor](images/studio.png)

![Run inspector with the actual approval and resumption attempts](images/attempts.png)

![Run inspector failure diagnosis with actionable remediation and safe checkpoint fork point](images/diagnosis.png)

![Free and Budget Model Gateway studio with live routing explanations, provider health, and token preflight](images/gateway.png)

## Features

- **Workspace Overview**: KPI cards (`/api/v1/metrics`), tool catalog (`/api/v1/tools`), one-click zero-credit offline demo starter, pending approval badge, and recent runs feed.
- **Visual DAG Workflow Studio**: interactive drag-and-drop SVG DAG canvas with zoom controls, curved edges, 6 preset templates (Release Review, Approval-Gated Publish, Memory Review, Conditional Branch, Multi-Agent Incident Triage, Free & Local Model Gateway Review), live Node Inspector drawer (including optional `model_route` and `routing_mode`), portable workflow bundle export/import, validation, publication, and run execution.
- **Runs, Diagnosis, Flight Recorder & Offline Replay**: live status-colored execution DAG, Attempts, automatic **Diagnosis** subtab (root cause, remediations, one-click Fork Safe Checkpoint, node timeline), sanitized SHA-256 **Flight Recorder** download, Events/Tools/Checkpoints tabs, offline replay diff table, and proportional trace waterfall with OTLP JSON export.
- **Approvals & Artifacts Center**: filterable durable approval queue with reason entry and one-click Approve/Deny, plus SHA-256 verified artifact preview and copy.
- **Evaluations & Regression Studio**: interactive offline evaluation suite runner and side-by-side baseline vs candidate regression comparison.
- **Free & Budget Model Gateway Studio**: workspace budget bars and SQL usage/cost analytics, live provider health & rate-limit monitor, dry-run **Explain Route** tester (`free_only`, `local_only`, `budget_controlled`, `quality_first`, `configured`), loopback local model discovery (Ollama / `llama.cpp` / OpenAI-compatible), preflight **Token Estimator**, and curated local & free-tier provider presets.
- **Schedules, Memory, Session State & Sandbox**: create interval or 5-field cron schedules with Run Now / Pause / Resume / Cancel, manage private memory and optimistic session state history, inspect MCP servers, and run safe sandbox policy dry-run checks.

## Security controls

- Disabled by default unless `--enable-ui` is passed.
- Zero external CDN assets; all HTML, CSS, and JS ship inside `agentos-server`.
- Enforces `Content-Security-Policy` (`default-src 'self'; script-src 'self'; frame-ancestors 'none'`), `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and loopback `Host`/`Origin` validation.
- Credentials are never embedded in UI assets or URLs.

## Browser verification

After the Python environment is ready, install Node and Chrome locally. From the repository root run

```console
npm ci --prefix tests/browser --ignore-scripts --no-audit --no-fund
npm test --prefix tests/browser
```

The pinned Playwright runner starts a temporary AgentOS profile on an ephemeral loopback port. It checks authentication, four templates, keyboard selection, malformed input, approval and denial, a real artifact, canceled and confirmed forks, replay comparisons, local-only browser requests, disconnect and panel widths at 390 CSS pixels. The test writes captures to ignored `output/playwright/` and disables traces and video. Keep failed-test diagnostics private. The [phone capture](images/mobile.png) was taken after an additional memory review. This is a narrow viewport in desktop Chrome. Physical phones and other browser engines remain untested.
