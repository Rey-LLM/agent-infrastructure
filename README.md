<p align="center">
  <img src="docs/images/banner.svg" alt="AgentOS — Local workflow execution, approvals, Free & Budget AI Gateway, and replay" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-2f855a.svg" alt="License: Apache-2.0"></a>
  <img src="https://img.shields.io/badge/python-3.12%20%7C%203.13-3776ab.svg" alt="Python 3.12 | 3.13">
  <a href="docs/releases/v0.2.0-beta.1.md"><img src="https://img.shields.io/badge/pre--release-v0.2.0--beta.1-d97706.svg" alt="Pre-Release: v0.2.0-beta.1"></a>
  <a href=".github/workflows/ci.yml"><img src="https://github.com/Rey-LLM/agent-infrastructure/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/client%20deps-pydantic%20only-0d9488.svg" alt="agentos-client dependency: pydantic only">
</p>

<p align="center">
  <b>Local-first, open-source infrastructure for Agent Studio, interactive Playground, Multi-Agent Teams, Model Arena, durable workflows, human approvals, offline replay, and free/budget model routing.</b>
</p>

<p align="center">
  <a href="#quick-start-zero-api-credits-required">Quick Start</a> &middot;
  <a href="#why-agentos">Why AgentOS</a> &middot;
  <a href="#agent-studio-playground-teams-templates--model-arena">Agent Studio &amp; Arena</a> &middot;
  <a href="#free--local-ai-gateway">Free &amp; Local AI</a> &middot;
  <a href="#visual-control-plane">Screenshots</a> &middot;
  <a href="#architecture">Architecture</a> &middot;
  <a href="#practical-examples">Examples</a> &middot;
  <a href="#transparent-limitations--open-release-gates">Limitations</a> &middot;
  <a href="#contributing">Contributing</a>
</p>

---

## Overview

**AgentOS v0.2.0-beta.1** (`0.2.0b1`) runs AI agents, multi-agent teams, Model Arena comparisons, and durable Python workflows locally with SQLite or in hosted mode with PostgreSQL and JWT authentication. It records each node attempt, human decision, and checkpoint so you can inspect failures, compare models honestly, and choose where to resume. The built-in demo and all 8 templates work offline with zero model credentials.

This is a **public beta pre-release** for developer evaluation — not a stable production release. See [v0.2.0-beta.1 release notes](docs/releases/v0.2.0-beta.1.md) and [verification and open gates](RELEASE_READINESS.md) before deployment.

---

## Why AgentOS?

| Task | How AgentOS handles it |
| --- | --- |
| Build & version AI agents without code | **Agent Studio** saves immutable versioned agent profiles with routing policies, pinned MCP/native tools, persistent memory, structured outputs, approval gates, SHA-256 portable bundles, A2A Agent Card exports, and workflow previews. |
| Test & debug interactively | **Agent Playground** streams SSE responses, renders tool-call receipts, tracks tokens/costs/timelines/session memory/diagnosis, supports inline Approve/Deny/Retry/Cancel, and exports SHA-256 reports. |
| Coordinate specialist agents safely | **Multi-Agent Teams** supports 6 bounded collaboration patterns (`supervisor_specialist`, `sequential`, `parallel`, `researcher_reviewer`, `developer_tester`, `planner_executor`) with static cycle validation, 4 context isolation policies, shared team budgets, and durable checkpoint resume. |
| Compare models objectively | **Model Arena** benchmarks configured free, local, and explicitly authorized models side by side on actual measured latency, tokens, SQL ledger cost, JSON validity, tool calling, and eval scores. |
| Try workflows & templates at $0 | `agentos demo` and **8 Agent Templates** run deterministically offline with zero LLM spend, or bind explicitly to authorized local models. |
| Diagnose, approve & replay runs | Inspect root-cause diagnosis, export redacted flight recorders, require durable human approvals surviving restarts, and run zero-side-effect offline replays or checkpoint forks. |
| Protect credentials & private memory | Recognizable secrets are rejected on covered writes (`422 secret_detected`). Private actor memory cannot egress to public model routes (`model_egress_denied`). |
| Integrate a Python application | Sync and async SDK (`agentos-client`) depends only on Pydantic, covering workflows, Agent Studio, Playground streaming, Teams, Templates, and Model Arena. |

---

## Quick Start (Zero API Credits Required)

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the repository root. If you installed uv with Python on Windows and it is missing from PATH, replace `uv` with `py -3.13 -m uv`. Both packages must have the same version. The locked sync installs them together.

```console
uv python install 3.12.16
uv sync --locked --all-packages --group dev
uv run --locked --all-packages agentos init --profile local
uv run --locked --all-packages agentos doctor --profile local
uv run --locked --all-packages agentos demo --profile local
```

If port 8765 is busy when starting the server, add `--port 0` to `agentos serve`. Use the printed port for the UI and pass `--url http://127.0.0.1:<port>` to client commands.

A fresh local profile produces output like this.

```text
Local profile ready at schema 0012_agent_studio_teams_arena.
Local profile ready (SQLite 3.55.0).
Fixture run <run-id> succeeded.
operator-checklist | migration | present
operator-checklist | rollback | missing
user-checklist | compatibility | present
user-checklist | known issues | missing
Model calls 2, cost USD 0.
```

### Launch the Local Visual Control Plane

```console
uv run --locked --all-packages agentos serve --profile local --enable-ui --enable-artifacts
```

1. Open **`http://127.0.0.1:8765/ui`** in your browser.
2. Paste the private bearer token from `~/.agentos/local.token` (or `<--data-dir>/local.token`) into the top connection bar.
3. Open **Agent Studio** to create and run versioned no-code agents, **Templates** to launch any of 8 ready-to-run agents/teams, **Playground** for streaming sessions, **Agent Teams** for multi-agent handoffs, **Model Arena** to compare configured models, or **Visual Workflow Studio** for durable DAGs.

---

## Agent Studio, Playground, Teams, Templates & Model Arena

All five higher-level capabilities reuse AgentOS's existing SQL persistence (`0012_agent_studio_teams_arena`), Model Gateway, MemoryStore, ToolRegistry/MCP, approval gates, and trace spans without duplicating infrastructure:

- **Agent Studio (`/api/v1/agents/*`)**: Create, edit, version, duplicate, validate, import/export (`PortableAgentBundle` with SHA-256 integrity), emit **A2A Agent Cards** (`/agent-card`), compile to workflow DAG previews, and run agents directly. Supports `free_only`, `local_only`, `budget_controlled`, `quality_first`, and `configured` routing; temperature/context/output bounds; persistent memory; pinned native & MCP tools; human approval gates; token/spend caps; and structured JSON schemas.
- **Agent Playground (`/api/v1/playground/*`)**: Real-time SSE streaming (`/turns/stream`), persistent conversation history, live status, inline tool-call receipts, measured token/cost usage, cancellation and retry, execution timeline, error diagnosis, optimistic session memory (`StateRevision`), inline Approve/Deny, and exportable SHA-256 execution reports.
- **Multi-Agent Teams (`/api/v1/teams/*`, `/api/v1/team-runs/*`)**: Assemble bounded teams across 6 patterns (`supervisor_specialist`, `sequential`, `parallel`, `researcher_reviewer`, `developer_tester`, `planner_executor`) with static cycle validation, explicit depth/handoff limits, 4 context isolation policies (`isolated`, `handoff_only`, `shared_read_only`, `shared_scoped`), team-wide budgets, durable stage checkpoints, and restart-safe approvals/resume.
- **8 Agent Templates (`/api/v1/agent-templates/*`)**: Ready-to-run `Programming Assistant`, `Code Reviewer`, `Research Assistant`, `Document Analyst`, `Software Testing Agent`, `Technical Documentation Writer`, `Multi-Agent Project Planner` (3-agent team), and `Release Readiness Reviewer`. Clearly separates deterministic `offline_demo` ($0) runs from authorized `model_gateway` local inference.
- **Model Arena (`/api/v1/arena/runs/*`)**: Benchmarks configured models on the identical prompt, reporting actual measured latency, token usage, SQL ledger API costs, structured JSON schema validity, tool-calling validity, and deterministic `expected_terms` eval scores. Paid candidates are blocked fail-closed (`paid_authorization_required`) unless explicitly authorized (`authorize_paid=true`).

### Try the Free & Local Model Gateway in One Command (No API Keys Needed)

```console
uv run --locked --all-packages python examples/free-gateway/demo_local_gateway.py
```

This self-contained script starts a temporary loopback mock Ollama + `llama.cpp` server and a disposable AgentOS gateway, demonstrating loopback discovery, four of the five routing modes (including unknown-pricing rejection), token compaction estimation, automatic `429 Retry-After` fallback during a real workflow run, SQL cost/fallback analytics (`$0.000000000`), and zero-egress offline replay.

---

## Free & Local AI Gateway

Opt in with `--enable-gateway` and a private `gateway.json` inside your profile directory. AgentOS supports **6 wire families** (`ollama`, `llama_cpp`, `compatible`, `openai`, `anthropic`, `gemini`) with strict loopback (`127.0.0.1`) or public HTTPS + DNS-filtered egress and `AGENTOS_KEY_*` environment credentials.

| Routing Mode | Selection & Safety Policy |
| --- | --- |
| **`free_only`** | Admits **only** candidates with explicit zero pricing (`input_nanos == 0` and `output_nanos == 0`) that are local loopback or declared `tier: "free"`. Rejects unpriced candidates (`unpriced_not_free`) and paid candidates (`paid_denied_in_free_mode`). Prefers local models over remote free tiers. |
| **`local_only`** | Admits **only** literal `127.0.0.1` endpoints (`ollama`, `llama_cpp`, or loopback `compatible`). Rejects any remote provider (`non_local_denied`). |
| **`budget_controlled`** | Rejects unpriced candidates (`unpriced_route`), enforces optional per-request `max_cost_nanos` alongside workspace SQL nanodollar reservations, and ranks candidates from cheapest to most expensive. |
| **`quality_first`** | Ranks eligible candidates by declared `quality_tier` (`high` > `standard` > `economy`), then context window, while still honoring classification, capability, rate-limit, and SQL budget checks. |
| **`configured`** | Preserves exact operator-defined candidate order (default for backward compatibility). |

For priced models the gateway reserves the input cost of the full context window plus the cost of the requested output before dispatch. An estimate may be smaller than the required hold. Provider request and token limits apply per gateway process. SQL workspace limits apply across workers. Missing usage or abrupt termination can leave a hold in place.

Before starting the server, run `uv run --locked --all-packages agentos doctor --gateway` to check the private file offline. Then start `agentos serve --enable-gateway` and use a second terminal for these checks. The [local model guide](docs/model-gateway.md) covers model IDs, endpoint paths and cold starts.

```console
uv run --locked --all-packages agentos models presets     # Browse Ollama, llama.cpp, OpenRouter :free, Groq, Gemini templates
uv run --locked --all-packages agentos models discover --require-local  # Fail if no configured local model is listed
uv run --locked --all-packages agentos models explain free-review --mode free_only
uv run --locked --all-packages agentos models health      # Circuit state, 429 hits, Retry-After cooldowns, recent RPM
uv run --locked --all-packages agentos models analytics   # Workspace SQL requests, fallbacks, tokens, nanodollars
uv run --locked --all-packages agentos models estimate --prompt "Review migration notes" --route free-review
```

Workflow `fixture_agent` nodes stay deterministic and offline by default; add `"model_route": "free-review"` and `"routing_mode": "free_only"` to opt a node into the gateway. See [docs/model-gateway.md](docs/model-gateway.md) and [examples/free-gateway/README.md](examples/free-gateway/README.md).

---

## Visual Control Plane

All dashboard HTML, CSS, and JavaScript ship inside `agentos-server` with **zero external CDN assets**, Light & Dark themes, keyboard Command Palette (`Ctrl+K` / `⌘K`), collapsible navigation sidebar, accessible `<dialog>` confirmations, and strict CSP (`default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'`). See [DESIGN.md](DESIGN.md) for the full design system. All captures below are genuine Playwright Chrome 159 screenshots from local disposable profiles.

<table>
  <tr>
    <td width="50%"><img src="docs/images/agent-studio.png" alt="Agent Studio No-Code Builder" width="100%"><br><sub><b>Agent Studio (No-Code Builder)</b> — immutable version history, routing &amp; memory policies, auto-pinned tools/MCP, A2A Card export, and live local test output</sub></td>
    <td width="50%"><img src="docs/images/playground.png" alt="Interactive Agent Playground" width="100%"><br><sub><b>Agent Playground</b> — SSE streaming thread, explicit execution-mode badge, inline tool-call table, retry/cancel, and tabbed Timeline/Usage/Memory/Diagnosis inspector</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/teams.png" alt="Multi-Agent Teams Workbench" width="100%"><br><sub><b>Multi-Agent Teams</b> — 6 bounded collaboration patterns, context isolation, SVG delegation topology preview, and structured handoffs ledger</sub></td>
    <td width="50%"><img src="docs/images/arena.png" alt="Model Arena Comparison Workbench" width="100%"><br><sub><b>Model Arena</b> — measured SVG latency comparison, tokens, SQL cost, JSON schema &amp; eval checks, and fail-closed paid authorization gate</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/dashboard.png" alt="AgentOS Execution Overview (Dark Theme)" width="100%"><br><sub><b>Execution Overview (Dark)</b> — inline KPI telemetry ledger, real outcome distribution bar, recent runs table, and tool catalog</sub></td>
    <td width="50%"><img src="docs/images/studio.png" alt="Visual Workflow Studio IDE" width="100%"><br><sub><b>Visual Workflow Studio</b> — 3-pane IDE workbench with pan/zoom SVG canvas, Canvas/Split/JSON modes, live node lint, and 6 templates</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/diagnosis.png" alt="Execution Debugger and Failure Diagnosis" width="100%"><br><sub><b>Execution Debugger &amp; Diagnosis</b> — synchronized status-colored DAG, root-cause diagnosis, safe checkpoint fork, and flight recorder export</sub></td>
    <td width="50%"><img src="docs/images/gateway.png" alt="Free and Budget Model Gateway Studio" width="100%"><br><sub><b>Free &amp; Budget Model Gateway</b> — SQL ledger budget meters, live provider token bar chart, capability-filtered catalog, and dry-run explainer</sub></td>
  </tr>
</table>

<details>
<summary>More real captures: 8 Agent Templates, Light Themes, Trace Waterfall, Attempt Timeline &amp; 390px Mobile Viewport</summary>

<table>
  <tr>
    <td width="50%"><img src="docs/images/templates.png" alt="8 Ready-to-Run Agent Templates" width="100%"><br><sub><b>8 Agent Templates</b> — deterministic Offline Demo ($0) clearly distinguished from Authorized Local/Free Model inference</sub></td>
    <td width="50%"><img src="docs/images/agent-studio-light.png" alt="Agent Studio Architectural Paper Light Theme" width="100%"><br><sub><b>Agent Studio (Architectural Paper Light)</b> — synchronous dual theme persisted locally</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/dashboard-light.png" alt="AgentOS Execution Overview (Light Theme)" width="100%"><br><sub><b>Execution Overview (Light Theme)</b> — high-contrast achromatic light surfaces</sub></td>
    <td width="50%"><img src="docs/images/waterfall.png" alt="Synchronized Trace Waterfall" width="100%"><br><sub><b>Trace Waterfall</b> — synchronized execution graph and proportional span duration timeline</sub></td>
  </tr>
  <tr>
    <td width="68%"><img src="docs/images/attempts.png" alt="Run Inspector Attempt Timeline" width="100%"><br><sub><b>Attempt Timeline</b> — fenced attempts showing durable approval wait and post-approval resumption</sub></td>
    <td width="32%"><img src="docs/images/mobile.png" alt="390px Mobile Viewport" width="100%"><br><sub><b>390px Narrow Viewport</b> — verified zero horizontal overflow across all 13 views</sub></td>
  </tr>
</table>

</details>

---

## Architecture

```mermaid
flowchart LR
  subgraph Client["Zero-Server-Dep Client (agentos-client · pydantic only)"]
    CLI["agentos CLI"]
    SDK["AgentOSClient / AsyncAgentOSClient"]
  end

  UI["Local Web Control Plane (/ui · strict CSP · zero CDN)"]

  subgraph Server["AgentOS Control Plane (agentos-server)"]
    API["FastAPI v1 Boundary (Loopback Bearer or Hosted JWT/RBAC)"]
    Compiler["Workflow DAG Compiler & SHA-256 Portable Bundles"]
    Worker["Durable Fenced-Lease Worker & Cron Scheduler"]
    Gateway["Free & Budget Model Gateway (Modes · Health · Discovery · SQL Budget)"]
    Broker["Fenced Tool Broker · Trusted Plugins · Scoped MCP"]
    Obs["Flight Recorder · Failure Diagnosis · Offline Replay · Evals · OTLP"]
  end

  DB[("SQLite WAL (local) / PostgreSQL 17 (hosted)")]
  Qdrant[("Optional Loopback Qdrant")]
  LocalModels["Local Models (Ollama · llama.cpp · Loopback OpenAI-Compat)"]
  PublicModels["Opt-In Public APIs (HTTPS + AGENTOS_KEY_*)"]

  CLI --> API
  SDK --> API
  UI --> API
  API --> Compiler --> DB
  API --> Worker --> DB
  API --> Obs --> DB
  Worker --> Broker --> DB
  Worker -. "opt-in model_route" .-> Gateway
  API --> Gateway --> DB
  Gateway --> LocalModels
  Gateway -. "public classification + SQL cap" .-> PublicModels
  API --> Qdrant
```

### Durable Run, Approval & Recovery Lifecycle

```mermaid
flowchart LR
  Submit["Submit Run (Idempotency-Key)"] --> Claim["Lease & Fence Step"]
  Claim --> Gate{"Durable Approval?"}
  Gate -- "Pending" --> Wait["Pause in SQL (waiting_approval)"]
  Wait -- "Approve" --> Resume["Resume Step & Publish SHA-256 Artifact"]
  Wait -- "Deny / Expire" --> Fail["Fail Closed (No Write Tool Dispatched)"]
  Gate -- "No Gate" --> Exec["Execute Step & Capture Checkpoint"]
  Exec --> Done["Terminal Run"]
  Resume --> Done
  Fail --> Diagnose["Run Diagnosis & Sanitized Flight Recorder"]
  Diagnose --> Fork["Fork Safe Pre-Failure Checkpoint (Fresh Approvals Required)"]
  Done --> Replay["Zero-Side-Effect Offline Replay"]
```

---

## Python SDK Snapshot

`agentos-client` depends **only on Pydantic** and ships both `AgentOSClient` and `AsyncAgentOSClient`:

```python
from agentos import AgentOSClient

with AgentOSClient.from_local_profile(port=8765) as client:
    templates = {t.id: t for t in client.list_templates()}
    rev = client.publish_workflow("release-review", templates["release-review"].spec)
    run = client.submit_run("release-review", rev.revision)
    done = client.wait_for_run(run.id)

    diagnosis = client.diagnose_run(done.id)
    replay = client.replay_run(done.id)
    recorder = client.export_flight_recorder(done.id)
    print(done.status, diagnosis.root_cause_category, replay.comparison, recorder.sha256[:12])
```

---

## Practical Examples

Every example below runs locally without paid API keys:

| Example | What It Demonstrates | Command |
| --- | --- | --- |
| [examples/release-review](examples/release-review/README.md) | Bundled offline 2-agent checklist DAG + join in SQLite | `uv run --locked --all-packages agentos demo --profile local` |
| [examples/free-gateway](examples/free-gateway/README.md) | Mock Ollama and `llama.cpp` endpoints exercise discovery, four routing modes, `429` fallback, SQL analytics and offline replay | `uv run --locked --all-packages python examples/free-gateway/demo_local_gateway.py` |
| [examples/approval-workflow](examples/approval-workflow/README.md) | Durable approval gate, SHA-256 `publish_report` artifact, offline replay, diagnosis & flight recorder | `uv run --locked --all-packages python examples/approval-workflow/run_example.py --port 8765` |
| [examples/offline-regression](examples/offline-regression/compare.py) | Catching a dropped checklist term via offline evaluation comparison (`delta = -0.5`) | `uv run --locked --all-packages python examples/offline-regression/compare.py --port 8765` |
| [examples/sdk-quickstart](examples/sdk-quickstart/README.md) | Repeatable SDK tour: templates, private memory, optimistic state, cron schedule, diagnosis, sandbox policy check, metrics | `uv run --locked --all-packages python examples/sdk-quickstart/quickstart.py --port 8765` |
| [examples/plugin](examples/plugin/README.md) | Isolated wheel packaging and SHA-256 pinned read-only plugin activation & denial smoke test | See [examples/plugin/README.md](examples/plugin/README.md) |

---

## Documentation Index

- **Project & Release**: [v0.2.0-beta.1 Pre-Release Notes](docs/releases/v0.2.0-beta.1.md) · [v0.1.0rc2 Notes](docs/releases/v0.1.0rc2.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [DESIGN.md](DESIGN.md) · [ROADMAP.md](ROADMAP.md) · [PRODUCT_STRATEGY.md](PRODUCT_STRATEGY.md) · [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) · [RELEASE_READINESS.md](RELEASE_READINESS.md) · [AUDIT_REPORT.md](AUDIT_REPORT.md) · [CHANGELOG.md](CHANGELOG.md)
- **Guides & Operations**: [Local Quick Start](docs/quickstart.md) · [Hosted Deployment & Backups](docs/deployment.md) · [Local Performance Measurements](docs/performance.md)
- **Subsystems**: [Free & Budget Model Gateway](docs/model-gateway.md) · [Memory & Session State](docs/memory.md) · [Tool Broker, Plugins & MCP](docs/tool-broker.md) · [Approvals, Artifacts & Sandbox](docs/security/approvals.md) · [Evaluations, Tracing & Analytics](docs/observability.md) · [Checkpoints, Replay, Flight Recorder & Schedules](docs/recovery-and-scheduling.md) · [Python SDK & CLI](docs/sdk-and-cli.md) · [Web Dashboard & Browser Tests](docs/dashboard.md)
- **Security & Community**: [Threat Model](docs/security/threat-model.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)

---

## Verified Capabilities & Transparent Limitations

### Pre-release checks (`v0.2.0-beta.1`, 17 December 2026)

| Check | Result |
| --- | --- |
| Offline test suite (`0012_agent_studio_teams_arena`) | **199 passed**, 55 deselected locally on Windows Python 3.12.16 (includes Agent Studio, Playground SSE streaming, Multi-Agent Teams, 8 Templates, Model Arena, Hosted RBAC/workspace isolation, and POSIX `0o600` config permission checks) |
| GitHub Actions CI (`4793faf`) | [Run `50052668154`](https://github.com/Rey-LLM/agent-infrastructure/actions/runs/50052668154) passed all **6/6 required jobs**: Ubuntu & Windows Python 3.12.16 / 3.13.18 offline suites, Ubuntu Linux bubblewrap isolation + timeout cleanup probe, Ubuntu disposable PostgreSQL 17 service lane (`0012` Studio/Teams tenant isolation), and Ubuntu Docker Compose build/migration/auth/restart check |
| Static checks & strict typing | `ruff check .`, `ruff format --check .` (145 files), `mypy packages` (69 source files), `node --check`, `git diff --check`, and secret scan all exit 0 |
| Chrome 159 browser journeys | **3 of 3 Playwright journeys passed** across all 13 views (`1280px`, `768px`, `390px`) with zero page errors, zero external requests, and zero horizontal overflow |
| Real local inference | One 24B model call through LM Studio completed the review workflow (`344 tokens`, `$0.00`); next request after restart returned `429 budget_exhausted` under a one-call cap |
| Distribution (`0.2.0b1`) | Both `0.2.0b1` wheels (`agentos-client` with sole dependency `pydantic`, `agentos-server`) and sdists built and verified in a fresh isolated environment (`uv pip check`, `agentos --version`, `init`, `doctor`, `demo`) |

See [release readiness](RELEASE_READINESS.md) and [v0.2.0-beta.1 release notes](docs/releases/v0.2.0-beta.1.md) for the exact scope and GitHub Actions results.

### Transparent Limitations & Open Release Gates

AgentOS is currently a **public beta pre-release (`v0.2.0-beta.1` / `0.2.0b1`)** with no claimed external production adoption. The following boundaries remain explicitly open before stable GA (see [RELEASE_READINESS.md](RELEASE_READINESS.md) and [AUDIT_REPORT.md](AUDIT_REPORT.md)):

1. **Guardrails have limits.** Models can follow malicious instructions in retrieved content. Secret detection is heuristic. Review inputs and exported records before sharing them.
2. **Untrusted code execution remains disabled (fail-closed).** `PolicyEnforcedSandbox` validates commands, paths, timeouts, and network flags and constructs Linux isolation arguments, but always returns `sandbox_unavailable` until a real Linux isolation executor is implemented and verified on Linux.
3. **Live paid model providers are opt-in and not called in automated CI.** Automated gateway tests use synthetic local HTTP fixtures so zero paid API spend occurs without explicit operator authorization (`AGENTOS_LIVE_SMOKE=enabled`).
4. **Deployment scope.** Ubuntu CI exercises the Compose evaluation stack. macOS, native ARM64 execution and production deployment are unverified.
5. **Vector embeddings.** Built-in `TermEmbeddings` uses deterministic 128-dimensional word hashing for offline reproducibility rather than neural semantic embeddings.

---

## Contributing

We welcome bug reports, security reviews, and pull requests. High-impact, self-contained contributor opportunities include:

- **Linux sandbox executor**: implement and test the Linux `bwrap`/namespace execution backend behind `PolicyEnforcedSandbox` with CPU, memory, PID, filesystem, and network isolation verification.
- **Platform coverage**. Test native ARM64 and macOS installation, operation and recovery.
- **Local & open-weight model presets / evaluators**: expand loopback discovery, structured output adapters, or practical offline regression evaluation suites.
- **Browser & accessibility testing**: extend `tests/browser/` Playwright coverage to Firefox/WebKit and keyboard-only workflows.

Read [CONTRIBUTING.md](CONTRIBUTING.md) for local setup and verification commands, [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for community norms, and [SECURITY.md](SECURITY.md) for private vulnerability reporting.

---

Licensed under the [Apache-2.0 License](LICENSE).
