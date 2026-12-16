<p align="center">
  <img src="docs/images/banner.svg" alt="AgentOS — Local workflow execution, approvals, Free & Budget AI Gateway, and replay" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-2f855a.svg" alt="License: Apache-2.0"></a>
  <img src="https://img.shields.io/badge/python-3.12%20%7C%203.13-3776ab.svg" alt="Python 3.12 | 3.13">
  <img src="https://img.shields.io/badge/status-v0.1.0rc1-d97706.svg" alt="Status: v0.1.0rc1">
  <a href=".github/workflows/ci.yml"><img src="https://github.com/Rey-LLM/agent-infrastructure/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

# AgentOS

**Local-first, open-source infrastructure for building, orchestrating, securing, evaluating, and debugging AI agent workflows — without requiring paid API credits to get started.**

Most agent frameworks make it easy to prototype a prompt loop, but hard to answer what went wrong, pause safely for human signoff before a side effect, replay a failed run without repeating writes, or route across local and free-tier models with strict cost guarantees. AgentOS puts durable SQL execution, explicit trust boundaries, transparent model routing, and offline debugging in a single Python workspace that runs on your laptop in seconds.

---

## Why AgentOS?

| Capability | What AgentOS provides |
| --- | --- |
| **Zero-credit offline Quick Start** | Run a full multi-agent workflow, durable approvals, artifacts, evaluations, and visual DAG dashboard locally on SQLite with zero external accounts or API keys. |
| **Free & Budget AI Gateway** | Opt-in routing across **Ollama**, **llama.cpp**, **OpenAI-compatible** (e.g., OpenRouter `:free`, Groq, LM Studio), **OpenAI**, **Anthropic**, and **Gemini** with `free_only`, `local_only`, `budget_controlled`, and `quality_first` modes, `Retry-After` / RPM cooldown fallbacks, dry-run routing explanations, loopback discovery, and SQL nanodollar budget accounting. **Unknown pricing is never treated as free.** |
| **Durable Checkpoints, Replay & Failure Diagnosis** | Every settled step records a durable checkpoint. Run zero-side-effect **Offline Replay** (`match` / `different` / `incomplete`), inspect automatic **Run Diagnosis** with recommended pre-failure fork points, and export secret-redacted SHA-256 **Flight Recorder** bundles. |
| **Human-in-the-Loop Approvals & Verified Artifacts** | Durable `Approval` nodes survive restarts, require explicit approve/deny decisions before executing `publish_report`, and never transfer prior approval authority onto forked runs. |
| **Portable Workflow Bundles & Templates** | Six reusable templates (including 3-specialist multi-agent incident triage and `free_only` gateway review) plus integrity-hashed export/import (`agentos workflows export|import`). |
| **Defense-in-Depth Security Boundaries** | Loopback-only local binding, owner-only ACLs, secret rejection (`422 secret_detected`), PEM/credential redaction on trace & flight-recorder exports, nonce-framed untrusted memory, scoped MCP client/server transports, and hosted PostgreSQL + JWT/RBAC mode. |

---

## Quick Start (Zero API Credits Required)

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run from the repository root:

```console
uv python install 3.12.16
uv sync --locked --all-packages --group dev
uv run --locked --all-packages agentos init --profile local
uv run --locked --all-packages agentos doctor --profile local
uv run --locked --all-packages agentos demo --profile local
uv run --locked --all-packages agentos serve --profile local --enable-ui --enable-artifacts
```

1. `agentos demo` runs a two-agent parallel checklist DAG and join in SQLite and prints the persisted run ID, findings, and `$0` fixture cost.
2. Open **`http://127.0.0.1:8765/ui`** in your browser and paste the private token from `~/.agentos/local.token` (or your `--data-dir/local.token`) into the connection bar.
3. Click **Run Offline Demo Now** on the Overview screen, or open **Visual DAG Studio** to publish and run any of the 6 built-in templates — including **Approval-Gated Publish** and **Multi-Agent Incident Triage**.
4. Want to connect local **Ollama** or **llama.cpp** or free-tier models? Add a private `gateway.json` in your profile directory (browse templates in the **Model Gateway** tab or run `agentos models presets`) and restart with `--enable-gateway`. See [docs/model-gateway.md](docs/model-gateway.md).

---

## Visual Control Plane (Real Local Captures)

All dashboard assets ship inside `agentos-server` with zero external CDN requests and strict CSP (`script-src 'self'; style-src 'self'; frame-ancestors 'none'`).

<table>
  <tr>
    <td><img src="docs/images/dashboard.png" alt="AgentOS Execution Overview" width="100%"><br><sub><b>Execution Overview</b> — live run outcomes, step/tool KPIs, and one-click offline demo</sub></td>
    <td><img src="docs/images/studio.png" alt="Visual DAG Studio" width="100%"><br><sub><b>Visual DAG Studio</b> — drag-and-drop SVG editor, Node Inspector, templates, and portable bundle import/export</sub></td>
  </tr>
  <tr>
    <td><img src="docs/images/diagnosis.png" alt="Run Inspector and Automatic Failure Diagnosis" width="100%"><br><sub><b>Failure Diagnosis &amp; Flight Recorder</b> — root-cause summary, remediations, safe checkpoint fork, and sanitized bundle export</sub></td>
    <td><img src="docs/images/gateway.png" alt="Free and Budget Model Gateway Studio" width="100%"><br><sub><b>Free &amp; Budget Model Gateway</b> — routing modes, dry-run explanations, loopback discovery, health, and token preflight</sub></td>
  </tr>
</table>

---

## Architecture

```mermaid
flowchart LR
  subgraph Client["Zero-Server-Dep Client (agentos-client)"]
    CLI["agentos CLI"]
    SDK["AgentOSClient / AsyncAgentOSClient"]
  end

  UI["Local Web UI (/ui, strict CSP, zero CDN)"]

  subgraph Server["AgentOS Control Plane (agentos-server)"]
    API["FastAPI v1 Boundary (Host/Origin/Bearer or Hosted JWT/RBAC)"]
    Compiler["DAG Compiler & Portable Bundles"]
    Worker["Durable Lease Worker & Scheduler"]
    Gateway["Free & Budget Model Gateway (Modes, Health, Discovery, SQL Budget)"]
    Broker["Fenced Tool Broker, Plugins & MCP"]
    Obs["Flight Recorder, Offline Replay, Evals & OTLP Traces"]
  end

  DB[("SQLite WAL (local) / PostgreSQL 17 (hosted)")]
  Qdrant[("Optional Loopback Qdrant")]
  LocalModels["Local Models (Ollama / llama.cpp / Loopback OpenAI-Compat)"]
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
  Gateway -. "public classification + budget" .-> PublicModels
  API --> Qdrant
```

---

## Practical Examples & Tutorials

- [examples/release-review/README.md](examples/release-review/README.md) — bundled offline two-agent checklist demo
- [examples/free-gateway/README.md](examples/free-gateway/README.md) — zero-credit local Ollama / `llama.cpp` Model Gateway setup and `free_only` workflow
- [examples/approval-workflow/README.md](examples/approval-workflow/README.md) — end-to-end durable approval, SHA-256 artifact publication, and offline replay
- [examples/offline-regression/compare.py](examples/offline-regression/compare.py) — offline evaluation suite and baseline-vs-candidate regression check
- [examples/sdk-quickstart/README.md](examples/sdk-quickstart/README.md) — Python SDK quickstart (workflows, memory, state, cron schedules, sandbox checks)
- [examples/plugin/README.md](examples/plugin/README.md) — isolated trusted read-only plugin packaging and activation smoke test

---

## Documentation

- **Core Architecture & Governance**: [ARCHITECTURE.md](ARCHITECTURE.md), [ROADMAP.md](ROADMAP.md), [PRODUCT_STRATEGY.md](PRODUCT_STRATEGY.md), [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md), [RELEASE_READINESS.md](RELEASE_READINESS.md), [AUDIT_REPORT.md](AUDIT_REPORT.md), [CHANGELOG.md](CHANGELOG.md)
- **Quick Start & Operations**: [Local Quick Start](docs/quickstart.md), [Hosted Deployment & Backups](docs/deployment.md), [Local Performance Measurements](docs/performance.md)
- **Subsystems**:
  - [Free & Budget Model Gateway](docs/model-gateway.md) — routing modes (`free_only`, `local_only`, `budget_controlled`, `quality_first`), Ollama / `llama.cpp` / OpenAI-compatible adapters, loopback discovery, health, analytics, and workflow integration
  - [Memory & Session State](docs/memory.md) — private actor-scoped memory, secret rejection, TTL/revocation, optimistic state revisions, optional local Qdrant projection
  - [Tool Broker, Plugins & MCP](docs/tool-broker.md) — fenced tool receipts, trusted read-only plugins, official MCP stdio & loopback Streamable HTTP transports with schema drift denial
  - [Approvals, Artifacts & Sandbox](docs/security/approvals.md) — durable approvals, approval-gated artifacts, fail-closed sandbox dry-run checks
  - [Evaluations, Tracing & Analytics](docs/observability.md) — offline eval suites, regression comparisons, secret-redacted spans, OTLP export
  - [Checkpoints, Replay, Flight Recorder & Schedules](docs/recovery-and-scheduling.md) — checkpoints, fork/resume, offline replay, automatic failure diagnosis, sanitized flight recorder bundles, portable workflow bundles, interval/cron schedules
  - [Python SDK & CLI Reference](docs/sdk-and-cli.md) — zero-server-dependency SDK and full CLI command set
  - [Local Web Dashboard & Visual DAG Studio](docs/dashboard.md) — walkthrough and Playwright browser verification
  - [Threat Model](docs/security/threat-model.md) & [Security Policy](SECURITY.md)

---

## Honest Security & Release Boundaries

AgentOS `v0.1.0rc1` is an open-source release candidate with explicit, documented boundaries (see [RELEASE_READINESS.md](RELEASE_READINESS.md) and [AUDIT_REPORT.md](AUDIT_REPORT.md)):

- **Heuristic prompt-injection detection is defense-in-depth, not complete security.** Memory and notes forwarded to models are framed with per-request boundary nonces and data-only notices, and heuristic matches emit telemetry spans, but language models can still be influenced by untrusted text.
- **Untrusted code execution remains disabled (fail-closed).** The shipped sandbox backend enforces policy validation and builds Linux isolation arguments, but always returns `sandbox_unavailable` until a verified Linux isolation executor is provisioned and tested on a real Linux host.
- **Live paid provider APIs are opt-in and unverified in automated CI.** All gateway tests use synthetic local HTTP fixtures so zero paid API spend occurs without explicit operator authorization.
- **Container builds and cross-platform runs**: Local verification has run on Windows x64 (CPython 3.12/3.13, SQLite, disposable PostgreSQL 17, Qdrant, Chrome Playwright). GitHub Actions CI is configured for Linux and Windows; Docker builds require a host with Docker.

---

## Contributing

Contributions are welcome! Good self-contained starting areas for external contributors include:

1. **Linux sandbox executor & tests**: implement and verify the `bwrap`/namespace execution path behind `PolicyEnforcedSandbox` on Linux with CPU, memory, PID, filesystem, and network isolation tests.
2. **Additional local/open-weight provider discovery & templates**: extend loopback discovery or add practical offline workflow templates and regression eval suites.
3. **Cross-platform testing & container verification**: test `Dockerfile` / `docker-compose.yml` hosted deployments and Linux/macOS CLI workflows.
4. **Dashboard accessibility & browser engine tests**: expand Playwright coverage across Firefox/WebKit and keyboard-only journeys.

See [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), and [SECURITY.md](SECURITY.md) to get started.

---

AgentOS is licensed under the [Apache-2.0 License](LICENSE).
