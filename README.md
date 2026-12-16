<p align="center">
  <img src="docs/images/banner.svg" alt="AgentOS — Local workflow execution, approvals, Free & Budget AI Gateway, and replay" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-2f855a.svg" alt="License: Apache-2.0"></a>
  <img src="https://img.shields.io/badge/python-3.12%20%7C%203.13-3776ab.svg" alt="Python 3.12 | 3.13">
  <a href="docs/releases/v0.1.0rc1.md"><img src="https://img.shields.io/badge/release-v0.1.0rc1-d97706.svg" alt="Release: v0.1.0rc1"></a>
  <a href=".github/workflows/ci.yml"><img src="https://github.com/Rey-LLM/agent-infrastructure/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/client%20deps-pydantic%20only-0d9488.svg" alt="agentos-client dependency: pydantic only">
</p>

<p align="center">
  <b>Local-first, open-source infrastructure for durable AI agent workflows, human approvals, offline replay, flight-recorder debugging, and free/budget model routing.</b>
</p>

<p align="center">
  <a href="#quick-start-zero-api-credits-required">Quick Start</a> &middot;
  <a href="#why-agentos">Why AgentOS</a> &middot;
  <a href="#free--local-ai-gateway">Free &amp; Local AI</a> &middot;
  <a href="#visual-control-plane">Screenshots</a> &middot;
  <a href="#architecture">Architecture</a> &middot;
  <a href="#practical-examples">Examples</a> &middot;
  <a href="#transparent-limitations--security-boundaries">Limitations</a> &middot;
  <a href="#contributing">Contributing</a>
</p>

---

## Overview

Building an AI agent prototype takes minutes. Operating one reliably — knowing **why** a step failed, pausing safely for **human signoff** before a write, **replaying** an incident offline without repeating side effects, or routing across **Ollama, `llama.cpp`, and free-tier APIs** without surprise bills — is where most agent stacks break down.

**AgentOS** is an Apache-2.0 Python control plane that runs on one laptop with SQLite (and scales to PostgreSQL + JWT/RBAC in hosted mode) with **zero paid API credits required** to install, explore, evaluate, and debug real multi-agent DAG workflows.

---

## Why AgentOS?

| Developer Problem | Common Pitfall in Agent Stacks | How AgentOS Handles It |
| --- | --- | --- |
| **Trying a workflow locally** | Requires cloud API keys, vector DBs, and containers before run #1. | `agentos init && agentos demo` runs a real 2-agent DAG on local SQLite with **$0 API spend**. |
| **Debugging a failed or interrupted run** | Re-running from a checkpoint re-executes downstream writes or calls paid models again. | **Offline Replay** compares recorded vs replayed steps with zero side effects and explicit `incomplete` flags (`uncaptured_memory`, `uncaptured_model_output`, `uncaptured_tool_output`). **Run Diagnosis** pinpoints the first failing node and safe pre-failure fork checkpoint; **Flight Recorder** exports a secret-redacted SHA-256 JSON bundle. |
| **Human-in-the-loop safety** | Approval state disappears on restart or carries over silently onto forked retries. | Durable `Approval` nodes survive restarts in SQL, gate SHA-256 `publish_report` artifacts, and **never transfer prior approval consent** onto a checkpoint fork. |
| **Free & budget model routing** | Missing prices get treated as `$0`; rate limits stall workflows with opaque retries. | **Unknown pricing (`price: null`) is never treated as free.** Routing modes (`free_only`, `local_only`, `budget_controlled`, `quality_first`) enforce SQL nanodollar holds, `Retry-After` / `rpm_limit` cooldown fallbacks, dry-run explanations, and loopback discovery for Ollama & `llama.cpp`. |
| **Credential & memory leakage** | Secrets slip into memory stores, trace attributes, or public model prompts. | Persisted inputs and portable bundles reject recognizable credentials (`422 secret_detected`); PEM blocks and keys are redacted from traces, approvals, and flight recorders; private workflow memory is blocked from `public` model routes (`model_egress_denied`). |
| **Heavy SDK lock-in** | Client packages pull in server frameworks, DB drivers, and LLM SDKs. | `agentos-client` has **one runtime dependency (`pydantic`)**, provides sync & async clients plus the full `agentos` CLI, and denies remote plain-HTTP credentials and HTTP 3xx redirects. |

---

## Quick Start (Zero API Credits Required)

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run from the repository root:

```console
uv python install 3.12.16
uv sync --locked --all-packages --group dev
uv run --locked --all-packages agentos init --profile local
uv run --locked --all-packages agentos doctor --profile local
uv run --locked --all-packages agentos demo --profile local
```

Verified output on a fresh local profile:

```text
Local profile ready at schema 0011_schedule_cron_and_indexes.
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
3. Click **Run Offline Demo Now** on the Overview screen, or open **Visual DAG Studio** to publish and run any of the 6 curated templates (including **Approval-Gated Publish** and **Multi-Agent Incident Triage**).

### Try the Free & Local Model Gateway in One Command (No API Keys Needed)

```console
uv run --locked --all-packages python examples/free-gateway/demo_local_gateway.py
```

This self-contained script starts a temporary loopback mock Ollama + `llama.cpp` server and a disposable AgentOS gateway, demonstrating loopback discovery, all 4 routing modes (including unknown-pricing rejection), token compaction estimation, automatic `429 Retry-After` fallback during a real workflow run, SQL cost/fallback analytics (`$0.000000000`), and zero-egress offline replay.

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

Key gateway inspection commands (`agentos models ...`):

```console
uv run --locked --all-packages agentos models presets     # Browse Ollama, llama.cpp, OpenRouter :free, Groq, Gemini templates
uv run --locked --all-packages agentos models discover    # Safe loopback-only model discovery (skips remote hosts)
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
    <td width="50%"><img src="docs/images/dashboard.png" alt="AgentOS Execution Overview (Dark Theme)" width="100%"><br><sub><b>Execution Overview (Dark)</b> — inline KPI telemetry ledger, real outcome distribution bar, recent runs table, and tool catalog</sub></td>
    <td width="50%"><img src="docs/images/studio.png" alt="Visual Workflow Studio IDE" width="100%"><br><sub><b>Visual Workflow Studio</b> — 3-pane IDE workbench with pan/zoom SVG canvas, Canvas/Split/JSON modes, live node lint, and 6 templates</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/diagnosis.png" alt="Execution Debugger and Failure Diagnosis" width="100%"><br><sub><b>Execution Debugger &amp; Diagnosis</b> — synchronized status-colored DAG, root-cause diagnosis, safe checkpoint fork, and flight recorder export</sub></td>
    <td width="50%"><img src="docs/images/gateway.png" alt="Free and Budget Model Gateway Studio" width="100%"><br><sub><b>Free &amp; Budget Model Gateway</b> — SQL ledger budget meters, live provider token bar chart, capability-filtered catalog, and dry-run explainer</sub></td>
  </tr>
</table>

<details>
<summary>More real captures: Light Theme, Trace Waterfall, Attempt Timeline &amp; 390px Mobile Viewport</summary>

<table>
  <tr>
    <td width="50%"><img src="docs/images/dashboard-light.png" alt="AgentOS Execution Overview (Light Theme)" width="100%"><br><sub><b>Architectural Paper Light Theme</b> — full high-contrast dual theme persisted locally</sub></td>
    <td width="50%"><img src="docs/images/waterfall.png" alt="Synchronized Trace Waterfall" width="100%"><br><sub><b>Trace Waterfall</b> — synchronized execution graph and proportional span duration timeline</sub></td>
  </tr>
  <tr>
    <td width="68%"><img src="docs/images/attempts.png" alt="Run Inspector Attempt Timeline" width="100%"><br><sub><b>Attempt Timeline</b> — fenced attempts showing durable approval wait and post-approval resumption</sub></td>
    <td width="32%"><img src="docs/images/mobile.png" alt="390px Mobile Viewport" width="100%"><br><sub><b>390px Narrow Viewport</b> — verified zero horizontal overflow across all 8 views</sub></td>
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
| [examples/free-gateway](examples/free-gateway/README.md) | End-to-end local Ollama/`llama.cpp` gateway demo: presets, discovery, all 4 routing modes, `429 Retry-After` fallback, SQL analytics, offline replay | `uv run --locked --all-packages python examples/free-gateway/demo_local_gateway.py` |
| [examples/approval-workflow](examples/approval-workflow/README.md) | Durable approval gate, SHA-256 `publish_report` artifact, offline replay, diagnosis & flight recorder | `uv run --locked --all-packages python examples/approval-workflow/run_example.py --port 8765` |
| [examples/offline-regression](examples/offline-regression/compare.py) | Catching a dropped checklist term via offline evaluation comparison (`delta = -0.5`) | `uv run --locked --all-packages python examples/offline-regression/compare.py --port 8765` |
| [examples/sdk-quickstart](examples/sdk-quickstart/README.md) | Repeatable SDK tour: templates, private memory, optimistic state, cron schedule, diagnosis, sandbox policy check, metrics | `uv run --locked --all-packages python examples/sdk-quickstart/quickstart.py --port 8765` |
| [examples/plugin](examples/plugin/README.md) | Isolated wheel packaging and SHA-256 pinned read-only plugin activation & denial smoke test | See [examples/plugin/README.md](examples/plugin/README.md) |

---

## Documentation Index

- **Project & Release**: [v0.1.0rc1 Release Notes](docs/releases/v0.1.0rc1.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [DESIGN.md](DESIGN.md) · [ROADMAP.md](ROADMAP.md) · [PRODUCT_STRATEGY.md](PRODUCT_STRATEGY.md) · [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) · [RELEASE_READINESS.md](RELEASE_READINESS.md) · [AUDIT_REPORT.md](AUDIT_REPORT.md) · [CHANGELOG.md](CHANGELOG.md)
- **Guides & Operations**: [Local Quick Start](docs/quickstart.md) · [Hosted Deployment & Backups](docs/deployment.md) · [Local Performance Measurements](docs/performance.md)
- **Subsystems**: [Free & Budget Model Gateway](docs/model-gateway.md) · [Memory & Session State](docs/memory.md) · [Tool Broker, Plugins & MCP](docs/tool-broker.md) · [Approvals, Artifacts & Sandbox](docs/security/approvals.md) · [Evaluations, Tracing & Analytics](docs/observability.md) · [Checkpoints, Replay, Flight Recorder & Schedules](docs/recovery-and-scheduling.md) · [Python SDK & CLI](docs/sdk-and-cli.md) · [Web Dashboard & Browser Tests](docs/dashboard.md)
- **Security & Community**: [Threat Model](docs/security/threat-model.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)

---

## Verified Capabilities & Transparent Limitations

### Locally Verified Gates (`v0.1.0rc1`, Windows x64, CPython 3.12.16)

- **Offline test suite**: **168 passed** (SQLite 3.55.0, Phases 1–12, Free & Budget Gateway, flight recorder, templates, security guards, SDK/CLI, UI CSP).
- **Disposable PostgreSQL 17 + Qdrant service lane**: **47 passed** (migrations `0001`–`0011`, leases, crash recovery, gateway SQL budget/analytics, live Qdrant outage/restart/reindex, hosted multi-tenant JWT/RBAC isolation).
- **Playwright Chrome 159 browser E2E**: **2/2 passed** (including 8-request initial load budget, Light/Dark themes, Command Palette `Ctrl+K`, accessible `<dialog>` confirmations, synchronized Execution Debugger DAG & Trace Waterfall, zero horizontal overflow across `1280px` laptop / `768px` tablet / `390px` mobile across all 8 views, approval/denial/fork/diagnosis journey, and Free & Budget Model Gateway with real SQL usage bar chart and capability filters).
- **Static & packaging checks**: `ruff check`, `ruff format --check`, strict `mypy packages` (61 files, 0 errors), `node --check`, `uv lock --check`, wheel builds (`agentos-client` sole dependency `pydantic`), and all 6 runnable examples verified.

### Transparent Limitations & Open Release Gates

AgentOS is currently a **release candidate (`v0.1.0rc1`)** with no claimed external production adoption. The following boundaries remain explicitly open before `v0.1.0` GA (see [RELEASE_READINESS.md](RELEASE_READINESS.md) and [AUDIT_REPORT.md](AUDIT_REPORT.md)):

1. **Heuristic prompt-injection detection is defense-in-depth, not complete security.** Untrusted notes and memory forwarded to models are wrapped with per-request boundary nonces and data-only notices, and heuristic indicators emit sanitized trace spans, but models can still be influenced by untrusted content.
2. **Untrusted code execution remains disabled (fail-closed).** `PolicyEnforcedSandbox` validates commands, paths, timeouts, and network flags and constructs Linux isolation arguments, but always returns `sandbox_unavailable` until a real Linux isolation executor is implemented and verified on Linux.
3. **Live paid model providers are opt-in and not called in automated CI.** Automated gateway tests use synthetic local HTTP fixtures so zero paid API spend occurs without explicit operator authorization (`AGENTOS_LIVE_SMOKE=enabled`).
4. **Cross-platform & container runtime verification.** Local test runs executed on Windows x64; GitHub Actions CI is configured for `ubuntu-latest` and `windows-latest`, and Docker Compose container builds require verification on a host with Docker.
5. **Vector embeddings.** Built-in `TermEmbeddings` uses deterministic 128-dimensional word hashing for offline reproducibility rather than neural semantic embeddings.

---

## Contributing

We welcome bug reports, security reviews, and pull requests. High-impact, self-contained contributor opportunities include:

- **Linux sandbox executor**: implement and test the Linux `bwrap`/namespace execution backend behind `PolicyEnforcedSandbox` with CPU, memory, PID, filesystem, and network isolation verification.
- **Cross-platform & container verification**: test Linux/macOS CLI workflows and Docker Compose hosted deployments on a Docker host.
- **Local & open-weight model presets / evaluators**: expand loopback discovery, structured output adapters, or practical offline regression evaluation suites.
- **Browser & accessibility testing**: extend `tests/browser/` Playwright coverage to Firefox/WebKit and keyboard-only workflows.

Read [CONTRIBUTING.md](CONTRIBUTING.md) for local setup and verification commands, [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) for community norms, and [SECURITY.md](SECURITY.md) for private vulnerability reporting.

---

Licensed under the [Apache-2.0 License](LICENSE).
