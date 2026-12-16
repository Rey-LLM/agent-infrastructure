# Changelog

## 0.1.0rc2

- Verify the PostgreSQL-backed Compose stack on Ubuntu, including migration, a non-root read-only API, authentication and restart.
- Harden Linux bubblewrap arguments and exercise a fixed isolation probe. Untrusted code execution remains disabled.
- Reject unavailable or forbidden model routes before invoking workflow tools. Allow local reads to use the configured route deadline.
- Keep running token totals, calculate when enough rate-limit capacity returns, preserve custom discovery prefixes and detect malformed catalogs.
- Add offline `doctor --gateway`, opt-in `models discover --require-local` and actionable local startup diagnostics. Upgrade the client and server together. No database migration is needed from RC1.

## RC1 follow-up

### Release candidate corrections

- Check full-window reservations against configured budgets before ranking model routes. Reserve RPM and TPM slots before awaiting storage. Keep bounded holds on invalid usage and finish settlement on cancellation.
- Reject site-local IPv6 destinations for public providers, verify bundle permission metadata and improve secret masking. Handle provider stream variants and HTTP-date retry delays.
- Fix stale dashboard responses, session revisions, exact cost display, clipboard errors, output selection, trace visibility and keyboard navigation within the existing interface.
- Include package READMEs in the Docker build context and validate the Compose setup profile. See the [audit](AUDIT_REPORT.md) for the finding-by-finding review.

### Earlier candidate changes

- Redesign the local Web Control Plane and establish a documented design system ([DESIGN.md](DESIGN.md)) with matching precision-carbon SVG brand identity (`docs/images/agentos.svg`, `docs/images/banner.svg`): dual Carbon Dark / Architectural Paper Light themes, collapsible sidebar (`[`), `Ctrl+K` Command Palette, accessible `<dialog>` confirmations, 3-pane Visual Workflow Studio IDE (pan/zoom, Canvas/Split/JSON switcher, live node lint, tabbed inspector), 3-pane synchronized Execution Debugger (clickable DAG highlighting across Attempts, Diagnosis, Trace Waterfall, Events & Tools), and Free & Budget Model Gateway real SQL-ledger SVG usage bar chart and capability-filtered catalog; verified across 3 visual Chrome Playwright passes at `1440px`, `1280px`, `768px`, and `390px`.
- Add `docs/releases/v0.1.0rc1.md` with public release notes, GitHub repository metadata, and release verification evidence; add complete PyPI/package metadata (`[project.urls]`, `keywords`, `classifiers`, package READMEs) to `agentos-client` and `agentos-server`.
- Add a self-contained zero-credit Free & Local Model Gateway demo (`examples/free-gateway/demo_local_gateway.py`), make `examples/sdk-quickstart/quickstart.py` idempotent across repeated runs on the same local profile, and include diagnosis and flight recorder output in `examples/approval-workflow/run_example.py`.
- Extend the Model Gateway with Free & Budget routing modes (`free_only`, `local_only`, `budget_controlled`, `quality_first`, `configured`), strict unknown-pricing rejection (`unpriced_not_free`), native `llama_cpp` loopback adapter, `Retry-After` and `rpm_limit` cooldown monitoring (`GET /api/v1/models/health`), loopback-only capability discovery (`POST /api/v1/models/discover`), dry-run routing explanations (`POST /api/v1/models/explain`), SQL cost/usage/fallback analytics (`GET /api/v1/models/analytics`), curated local/free presets (`GET /api/v1/models/presets`), token preflight estimation (`POST /api/v1/models/estimate`), and opt-in workflow node gateway integration (`FixtureAgent.model_route`, `routing_mode`) with private-memory egress protection (`model_egress_denied`).
- Add read-only automatic run failure diagnosis (`GET /api/v1/runs/{run_id}/diagnosis`), sanitized SHA-256 flight recorder exports (`GET /api/v1/runs/{run_id}/flight-recorder`), curated reusable workflow templates (`GET /api/v1/templates`, including 3-specialist multi-agent incident triage), and integrity-checked portable workflow bundle export/import (`GET .../export`, `POST /api/v1/workflows/import`).
- Upgrade the local Web Dashboard with a one-click zero-credit offline demo starter, Diagnosis subtab with safe checkpoint fork button, Flight Recorder download, portable workflow bundle import/export, and the interactive Free & Budget Model Gateway Studio, verified in Chrome Playwright tests with new captures.
- Add contributor community documentation (`SECURITY.md`, `CODE_OF_CONDUCT.md`), GitHub issue and pull request templates, original SVG project logo/banner assets, and GitHub-hosted CI covering lint, typecheck, UI syntax, full offline tests on Linux/Windows, and disposable PostgreSQL tests.
- Reject HTTP 3xx redirects explicitly (`redirect_denied`) in `AgentOSClient` without following redirects.
- Require unique evaluation case IDs and nonempty expectations. Reject mismatched comparisons with HTTP 409. See the [offline regression tutorial](docs/observability.md).
- Restrict CLI token discovery to the local IPv4 loopback root. For hosted use, supply a short-lived credential with `--token-stdin`. The SDK rejects sending tokens over remote plain HTTP.
- Signal workers after committed submissions and approvals, preserve polling recovery, serialize schedule changes and defer full queues. Added a [reproducible local benchmark](docs/performance.md).
- Add explicit PostgreSQL workspace provisioning, reject unconfigured hosted verification keys and unknown tenant claims, and align Compose with the hosted CLI. Hosted serving now requires a fixed port and rejects local-only switches. HS256 keys require at least 32 bytes. See [deployment](docs/deployment.md) before upgrading.
- Load the active dashboard panel on demand, clear token fields, follow submissions, show attempt timelines and incomplete replay reasons, and confirm live forks. Added a local Chrome workflow test and real screenshots.
- Settle terminal checkpoint forks, re-evaluate conditions, bind retries to the source checkpoint and require fresh approval before a new write.
- Report missing memory or tool inputs explicitly during replay. Comparing an active run now returns 409.
- Reject recognizable secrets in additional persisted inputs, redact private key bodies and recheck older trace and approval records on read.
- Frame all memory supplied to the local model gateway as untrusted data.
- Verify a staged SQLite snapshot before replacing a profile. Backup requires a new destination on a filesystem supporting hard links. Restore requires the current packaged schema and local workspace.

## 0.1.0rc1

The repository baseline at `216dc3a` includes the offline checklist workflow, durable orchestration, model gateway, private memory, tool broker, approvals, evaluations, checkpoints, SDK, dashboard and hosted deployment configuration. See [release readiness](RELEASE_READINESS.md) for verification boundaries.
