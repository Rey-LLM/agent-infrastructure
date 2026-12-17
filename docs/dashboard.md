# Local Web Control Plane and Visual Workflow Studio

Start the local control plane UI explicitly with:

```console
uv run --locked --all-packages agentos serve --profile local --enable-ui --enable-artifacts
```

Open `http://127.0.0.1:8765/ui` in a local browser and paste the contents of `local.token` into the top connection bar.

See [DESIGN.md](../DESIGN.md) for the complete visual design system, Dual Theme tokens (Carbon Dark & Architectural Paper Light), typography scale, layout architecture, and anti-slop engineering rules.

## Review a change locally

1. Initialize a new profile using the [quick start](quickstart.md). The server above explicitly enables artifact writes. Keep the local token private and disconnect before sharing a screen. A failed sign-in clears the token field immediately.
2. Press `Ctrl+K` (`⌘K`) or choose **Open Studio**, leave **Release Review** selected, then **Validate** (`Ctrl+Enter`) and **Publish & Run**. Use `Enter` or `Space` on a graph node to edit it with the keyboard. Drag nodes to rearrange, drag the canvas background to pan, or scroll to zoom (`1:1` resets).
3. Inspect the synchronized Execution Debugger. Clicking any node in the status-colored DAG filters and highlights matching rows across **Attempts**, **Diagnosis**, **Trace Waterfall**, **Events**, and **Tools**. The inspector follows a new run for up to 15 one-second polls. Attempt times use UTC and display step fence numbers, including resumptions after durable approvals.
4. Choose **Offline Replay** on a terminal run. A `match` compares recorded results with zero side effects. An `incomplete` comparison explains which input was uncaptured (for example private memory). **Fork Run** prompts through an accessible in-page `<dialog>` confirmation and starts live work requiring fresh approvals.
5. Load the approval template, set a new workflow ID, and run it. Follow **Review approval**, check the run ID and action, and approve. Refresh the artifact list after the publisher finishes and open **View**. Repeat with **Deny** and confirm that the run fails without writing a second artifact. The failed row in the screenshots comes from this deliberate denial.

![Local execution overview in Dark theme with completed runs and one denied publication](images/dashboard.png)

![Local execution overview in Architectural Paper Light theme](images/dashboard-light.png)

![Approval workflow in the 3-pane Visual Workflow Studio](images/studio.png)

![Execution debugger attempt timeline with fenced approval and resumption](images/attempts.png)

![Synchronized Trace Waterfall duration timeline](images/waterfall.png)

![Execution debugger failure diagnosis with actionable remediation and safe checkpoint fork](images/diagnosis.png)

![Free and Budget Model Gateway with SQL ledger usage chart, capability-filtered catalog, dry-run explainer, and token preflight](images/gateway.png)

![Visual Agent Studio in Dark theme with version history, routing policy, memory, tools, and live local model test output](images/agent-studio.png)

![Interactive Agent Playground with streamed output, inline tool call receipt, and Timeline inspector](images/playground.png)

![Multi-Agent Teams designer with SVG delegation topology and structured handoffs ledger](images/teams.png)

![8 ready-to-run Agent Templates with explicit Offline Demo vs Authorized Local Model toggle](images/templates.png)

![Model Arena comparing local models with real SVG latency bars, structured JSON validity, eval scores, and fail-closed paid blocking](images/arena.png)

## Features & Keyboard Navigation

- **Coherent Shell & Productivity**: Collapsible navigation sidebar (`[` shortcut), workspace breadcrumb, `Ctrl+K` / `⌘K` Command Palette for instant view/template/action jumping, synchronous Dark/Light theme switcher with dynamic Sun/Moon icon, and accessible `<dialog>` confirmations for consequential actions.
- **Execution Overview**: Inline 5-column KPI telemetry ledger (`/api/v1/metrics`), real outcome distribution bar (or one-click zero-credit offline demo starter on fresh profiles), recent runs data table, and registered tool catalog (`/api/v1/tools`).
- **Agent Studio (No-Code Builder)**: Visual builder for versioned agents with model/provider routing (`free_only`, `local_only`, `budget_controlled`, `quality_first`, `configured`), temperature/context/token limits, persistent memory, auto-pinned tools & MCP servers, human approval requirements, structured output schemas, SHA-256 portable bundle import/export, A2A Agent Card export, compile-to-workflow preview, and immediate Save & Run testing.
- **Agent Playground**: Interactive SSE streaming console with conversation history, explicit `OFFLINE DEMO` vs `MODEL GATEWAY` execution badges, inline tool-call receipts, Approve/Deny/Retry/Cancel controls, tabbed `Timeline` / `Usage` / `Memory` / `Diagnosis` inspector, and SHA-256 execution report export.
- **Multi-Agent Teams**: Visual team designer supporting 6 collaboration patterns (`supervisor_specialist`, `sequential`, `parallel`, `researcher_reviewer`, `developer_tester`, `planner_executor`), 4 context isolation policies, team-wide call/token/depth/handoff budgets, live SVG delegation topology preview, structured handoff table, and inline Approve/Deny/Resume controls.
- **Agent Templates**: Gallery of 8 ready-to-run developer and governance templates (`Programming Assistant`, `Code Reviewer`, `Research Assistant`, `Document Analyst`, `Software Testing Agent`, `Technical Documentation Writer`, `Multi-Agent Project Planner`, `Release Readiness Reviewer`) with clear separation between deterministic `offline_demo` ($0) and authorized local/free `model_gateway` execution.
- **Model Arena**: Side-by-side comparison across configured models measuring actual latency (proportional SVG bar chart), tokens, SQL ledger cost, JSON schema validity, tool-calling validity, and deterministic eval scores, blocking paid candidates unless explicit consent is checked.
- **Visual Workflow Studio**: 3-pane IDE workbench with node toolrail, drag/pan/zoom dot-grid SVG canvas, `Canvas` / `Split` / `JSON` mode switcher, client-side node schema lint highlighting, docked `Node` / `Published` / `Templates` inspector (including optional `model_route`, `routing_mode`, tools, memory query, and branch conditions), 6 curated templates, and SHA-256 portable bundle export/import.
- **Execution Debugger & Flight Recorder**: 3-pane synchronized workspace with status-filterable run rail, clickable status-colored execution DAG, **Attempts**, automatic **Diagnosis** (root cause, remediations, safe checkpoint fork, node timeline), proportional **Trace Waterfall**, **Checkpoints**, **Replay Diff**, **Events**, **Tools**, plus sanitized SHA-256 **Flight Recorder** and OTLP JSON export.
- **Approvals & Artifacts**: Filterable durable approval queue with optional decision reason and Approve/Deny actions, alongside SHA-256 verified artifact preview and copy.
- **Evaluations & Traces**: Deterministic offline evaluation suite runner, baseline vs candidate regression comparison, and workspace trace span ledger.
- **Free & Budget Model Gateway**: Workspace SQL budget meters (explicit `$0 hard cap` clarity), real SVG horizontal bar chart of actual SQL ledger provider token usage, capability-filterable Model Catalog & Live Health table (`All`, `Free Only`, `Local`, `Tools`, `Structured`), dry-run **Routing Explanation Tester** (`free_only`, `local_only`, `budget_controlled`, `quality_first`, `configured`), loopback local model discovery (Ollama / `llama.cpp`), **Token Preflight** estimator, and operator preset templates.
- **Schedules, Memory, Session State & Security**: Interval and 5-field UTC cron schedules, private actor memory with Qdrant index status, optimistic session state history, approved MCP server listing, and fail-closed sandbox policy summary + dry-run policy check.

## Security controls

- Disabled by default unless `--enable-ui` is passed.
- Zero external CDN assets or remote fonts; all HTML, CSS, and JS ship inside `agentos-server`.
- Enforces strict `Content-Security-Policy` (`default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'`), `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and loopback `Host`/`Origin` validation.
- Credentials remain in browser tab memory only and are never written to `localStorage`, `sessionStorage`, DOM attributes, or URLs.

## Browser verification

After the Python environment is ready, install Node and Chrome locally. From the repository root run:

```console
npm ci --prefix tests/browser --ignore-scripts --no-audit --no-fund
npm test --prefix tests/browser
```

The pinned Playwright runner starts temporary AgentOS profiles on ephemeral loopback ports across 3 end-to-end journeys. It verifies authentication, initial 8-request load budget, sidebar collapse, `Ctrl+K` Command Palette, Visual Workflow Studio view modes/zoom/validation/keyboard selection, synchronized Execution Debugger DAG node focus, accessible `<dialog>` fork confirmations, approval/denial/artifact/diagnosis/waterfall/replay journeys, Free & Budget Model Gateway real SQL usage chart + capability filters + dry-run explain + loopback discovery + token preflight, Agent Studio build/run/A2A Card, Playground SSE streaming + tool calls + inspector tabs, all 8 Agent Templates + Multi-Agent Project Planner execution, Multi-Agent Teams topology + structured handoffs, Model Arena multi-model comparison + fail-closed paid blocking, Light & Dark theme switching, zero external requests, zero page errors, and zero horizontal overflow across laptop (`1280px`), tablet (`768px`), and mobile (`390px`) viewports across all 13 views. The [phone capture](images/mobile.png) was taken in desktop Chrome at `390x820`; physical phones and Firefox/WebKit engines remain untested.
