# AgentOS Design System (`DESIGN.md`)

## 1. Visual Direction & Design Read

**Design Read:** *Precision local-first agent engineering and operations workbench — true-neutral carbon and architectural paper surfaces, 1px hairline structural dividers, monochrome primary actions, a single restrained Cobalt Ink selection/data accent, compact tabular density, and zero decorative AI-dashboard clichés.*

AgentOS is an operational tool for Python engineers inspecting execution attempts, reviewing human approval gates, comparing offline replays, and verifying model routing budgets. Every visual decision optimizes for **cognitive clarity, alignment, and scan speed** rather than marketing flair.

---

## 2. Anti-Slop Principles

The AgentOS UI explicitly forbids:
- Purple-blue or teal-glow gradient backdrops, decorative glowing borders, and glassmorphism blur layers.
- Generic dark-navy (`#090f19`) surfaces and neon/mint button accents.
- Card-in-card nesting (e.g., rounded list items stacked inside bordered cards on every tab).
- Pill/badge proliferation on every table row and section header.
- Identical 2-column card grids repeated across unrelated screens.
- Large marketing headlines, decorative eyebrow labels, emojis, or fake charts inside operational screens.
- External CDNs, third-party font fetches, or inline CSS styles (`style="..."` / `element.style.*`), preserving AgentOS's strict `Content-Security-Policy` (`default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'`).

---

## 3. Color System (Dark & Light Themes)

Surfaces use **pure achromatic neutrals** (zero navy/purple cast in Dark mode; crisp architectural paper in Light mode). Structural depth comes from subtle luminance steps and `1px` hairline dividers rather than heavy drop shadows.

### Surface, Border & Text Tokens

| Token | Dark Theme (`data-theme="dark"`, default) | Light Theme (`data-theme="light"`) | Role |
| --- | --- | --- | --- |
| `--bg` | `#09090B` | `#FAFAFA` | Application shell canvas |
| `--surface` | `#111114` | `#FFFFFF` | Primary workbench surface |
| `--surface-subtle` | `#17171B` | `#F4F4F5` | Table headers, secondary rails, code blocks |
| `--surface-hover` | `#1F1F25` | `#ECECEF` | Interactive row / control hover state |
| `--border` | `#24242B` | `#E4E4E7` | 1px structural hairline dividers |
| `--border-strong` | `#35353F` | `#D1D1D6` | Input frames, focused boundaries |
| `--text` | `#F4F4F6` | `#111113` | Primary ink (AAA contrast) |
| `--text-secondary` | `#A1A1AA` | `#52525B` | Secondary labels and descriptions |
| `--text-muted` | `#848491` | `#6E6E77` | Metadata, units, table headers (≥4.5:1 AA) |

### Primary Action & Restrained Brand Accent

| Token | Dark Theme | Light Theme | Role |
| --- | --- | --- | --- |
| `--action-bg` | `#F4F4F6` | `#111113` | Primary button fill (monochrome high-contrast) |
| `--action-text` | `#09090B` | `#FAFAFA` | Primary button ink |
| `--action-hover` | `#E4E4E7` | `#27272A` | Primary button hover |
| `--accent` | `#5E8BF7` | `#1D4ED8` | Single brand accent: focus rings, selected DAG nodes, active tab underline, primary data series |
| `--accent-soft` | `rgba(94, 139, 247, 0.14)` | `rgba(29, 78, 216, 0.08)` | Selected row / active node fill |

### Semantic Status Tokens (Dot + Text, Never Noisy Pills)

| Semantic State | Dark Theme | Light Theme | Usage |
| --- | --- | --- | --- |
| `--ok` | `#22C55E` | `#15803D` | `succeeded`, `approved`, `healthy`, `match`, `active` |
| `--warn` | `#EAB308` | `#B45309` | `waiting_approval`, `pending`, `degraded`, `incomplete`, `paused` |
| `--err` | `#EF4444` | `#B91C1C` | `failed`, `denied`, `expired`, `rate_limited`, `circuit_open`, `different` |
| `--info` | `#5E8BF7` | `#1D4ED8` | `running`, `claimed`, `queued` |

Status indicators render as a `6px` circular dot (`span.status-dot`) paired with crisp plain text rather than heavy colored pill capsules.

---

## 4. Typography & Numeric Discipline

- **UI Sans (`--font-sans`):** `ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif` (100% self-hosted, zero network calls).
- **Technical Mono (`--font-mono`):** `"JetBrains Mono", "Cascadia Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`.
- **Scale & Hierarchy:**
  - View title (`h1`): `18px`, weight `600`, letter-spacing `-0.02em`, line-height `1.3`.
  - Section heading (`h2` / `h3`): `12px`, weight `600`, letter-spacing `0.02em`, `--text-secondary` (sentence/title case or concise uppercase strictly for table column headers).
  - Body / Table cell: `13px`, line-height `1.45`.
  - Secondary / Technical metadata: `12px`, `font-variant-numeric: tabular-nums`.
- **Monospace Rule:** Use `--font-mono` strictly for run/workflow/node IDs, SHA-256 hashes, timestamps, latencies, token/nanodollar values, cron expressions, command paths, and JSON specs — never for prose.

---

## 5. Spacing, Borders & Radii

- **Base grid:** `4px` increments (`4`, `8`, `12`, `16`, `20`, `24`).
- **Radii:** Tight technical radii only — `6px` for buttons/inputs/dialogs, `4px` for small controls and graph nodes, `0px` for full-bleed structural split panes and table regions.
- **Containment:** Prefer `1px solid var(--border)` hairline dividers and surface luminance shifts (`--bg` vs `--surface` vs `--surface-subtle`) over nested bordered boxes.

---

## 6. Layout Architecture by Screen

Each view uses a layout tailored to its operational task:

1. **Application Shell:** `44px` sticky utility header (sidebar collapse toggle, workspace breadcrumb, API health dot, `Ctrl+K` Command Palette trigger, synchronous Light/Dark theme switch with dynamic Sun/Moon icon, auto-refresh toggle, in-memory token connect/disconnect) + collapsible `208px`/`48px` left sidebar with grouped navigation (`Operations`, `Authoring`, `Governance`) spanning 13 operational views.
2. **Overview:** Full-width 5-column **Inline KPI Telemetry Strip** -> **Outcome Distribution Strip** (or zero-credit Quick-Start bar when empty) -> asymmetric `1.55fr / 1fr` split with a **Recent Runs Table** on the left and a **Tool Catalog Rail** on the right.
3. **Agent Studio (No-Code Builder):** Top action bar (`Validate`, `Save Version`, `Duplicate`, `Import`/`Export` SHA-256 bundle, `A2A Card`, `To Workflow`) -> 3-pane workbench: left `248px` **Saved Agents & Version History Rail**, center structured configuration sections (Identity, Model & Routing Policy, Memory/Tools/Capabilities, Approvals/Budgets/Structured Output), and right `320px` **Test & Inspect Runner** displaying live runtime receipts and telemetry.
4. **Agent Playground:** 3-pane conversational workbench: left `248px` **Sessions Rail** with live turn counts -> center **Streaming Conversation Thread** (SSE token output, explicit `OFFLINE DEMO` vs `MODEL GATEWAY` tags, inline tool-call tables, Approve/Deny/Retry/Cancel controls, composer) -> right `316px` tabbed **Inspector** (`Timeline`, `Usage`, `Memory`, `Diagnosis`) and SHA-256 report export.
5. **Multi-Agent Teams:** Asymmetric 2-pane designer and runner: left **Team Designer** (6 collaboration patterns, 4 context isolation policies, team-wide budgets, member roster, live SVG **Delegation Topology Preview**) -> right **Saved Teams, Runs & Structured Handoffs Table** with inline Approve/Deny and Resume Checkpoint actions.
6. **Agent Templates:** Mode selector bar (`Offline Demo ($0, deterministic)` vs `Authorized Local/Free Model`) with an explicit mode notice strip -> dense single-table catalog of all 8 curated agent and team templates (`Customize` and `Instantiate & Run`).
7. **Visual Workflow Studio (IDE Workbench):** Full-width toolbar -> 3-zone workbench: compact left **Node Palette Rail** (`44px`), interactive center **SVG DAG Canvas** (drag nodes, drag background to pan, wheel/button zoom, fit-to-view, live error highlighting, Canvas / Split / JSON Spec views), and right **Docked Inspector** (`312px`, tabbed `Node` / `Published` / `Templates`).
8. **Execution Debugger & Flight Recorder:** Master-detail split: left `264px` **Run Index** with status filter -> right **Synchronized Debugger** featuring an interactive status-colored Execution DAG (clicking a node highlights/filters its step across **Attempts**, **Diagnosis**, **Waterfall**, **Checkpoints**, **Replay Diff**, and **Events & Tools**), expandable step findings, and an in-page accessible `<dialog>` confirmation modal for checkpoint forks and run cancellation.
9. **Free & Budget AI Gateway & Model Arena:** Gateway view displays SQL budget meters, real SVG provider usage bar chart, capability-filterable catalog, dry-run routing explainer, loopback discovery, and token preflight. **Model Arena** uses an asymmetric `0.78fr / 1.42fr` split (`.arena-split`) pairing task/candidate selection and explicit paid consent on the left with a real proportional SVG **Measured Latency Bar Chart**, 7-column comparison ledger (`Candidate`, `Status`, `Latency`, `Tokens`, `Cost`, `JSON / Tools`, `Eval`), and saved output history on the right.
10. **Approvals & Artifacts, Evals & Traces, Schedules & Memory, Security & Sandbox:** Structured hairline tables and master-detail detail panes with zero card-in-card nesting.

---

## 7. Data Visualization Rules

- Use **SVG bar charts** for real per-provider token/attempt comparisons (with axis labels, numeric readouts, and zero decorative gradients or 3D effects).
- Use **proportional SVG waterfall bars** for span durations relative to trace start/end bounds.
- Use **directed Bezier SVG graphs** for workflow structure and live execution status.
- Use **structured HTML tables** (`tabular-nums`, sticky headers) for precise multi-column inspection.
- Never render decorative charts when no real data exists; display a concise empty state explaining how to generate data.

---

## 8. Accessibility, Motion & Security Constraints

- Visible `2px` `--accent` focus outlines via `:focus-visible` on every interactive control and SVG graph node (`role="button"`, `tabindex="0"`, Enter/Space selection).
- Keyboard shortcuts: `Ctrl+K` / `⌘K` opens the Command Palette; `Escape` closes dialogs; `[` toggles sidebar collapse.
- `@media (prefers-reduced-motion: reduce)` disables all CSS transitions.
- Responsive breakpoints tested at Desktop (`1440px`), Laptop (`1280px`), Tablet (`768px`), and Mobile (`390px`) with zero horizontal body overflow.
- Zero inline styles (`style=` forbidden), zero external URLs, in-memory-only bearer token cleared on auth failure or disconnect.

---

## 9. Browser Visual Verification & Refinement Passes

Verified against the live local server in Chrome 159 via `tests/browser/dashboard.spec.cjs` across Desktop (`1440px`), Laptop (`1280px`), Tablet (`768px`), and Mobile (`390px`) viewports in both Dark and Light themes:

1. **Pass 1 (Structure & Visual Hierarchy):** Eliminated mid-transition theme flash on buttons via synchronous `.no-theme-transition` toggling; applied native `color-scheme` and `accent-color` for dark-mode form controls; corrected `.data-table .col-right` specificity; widened and left-aligned Execution Debugger mini-DAG nodes (`142px`) so full node IDs render without ellipsis; fixed stretched SVG `rx` distortion on low-percentage budget bars and surfaced `$0 hard cap`; placed Routing Explanation controls in a 3-column grid; removed dead KPI grid corners on tablet/mobile and hid the desktop sidebar collapse control below `900px`.
2. **Pass 2 (Typography, Theme & Micro-Interactions):** Added dynamic Sun/Moon theme icon and accessible labels; added compact `.data-table-compact` styling so all 5 dry-run routing explanation columns fit cleanly without horizontal scrolling; normalized zero-cost USD formatting (`$0.00`); softened disabled destructive buttons to readable neutral states; added complete `aria-label` coverage on Studio toolrail buttons.
3. **Pass 3 (Complete Secondary-View & Accessibility Audit):** Visually audited Trace Waterfall, Evals & Traces, Schedules & Memory, and Security & Sandbox; fixed `policy.timeout_seconds` mapping (and surfaced CPU/memory sandbox limits); deduplicated `step:`/`tool:` waterfall span prefixes and widened the waterfall label track; added explicit empty-state placeholders for evaluation comparison dropdowns.
4. **Pass 4 (Agent Studio, Playground, Teams, Templates & Model Arena Audit):** Audited all 5 new screens across Dark & Light themes and verified zero horizontal overflow across all 13 views at `1280px`, `768px`, and `390px`. Prevented checkbox flex compression inside `.check-inline` and moved boolean toggles into dedicated `.toolbar` rows above `.form-grid` in Agent Studio; capped the saved-agents rail height so `Version history` remains visible immediately; synchronized Playground session turn badges (`1t`) immediately upon turn completion; and introduced the asymmetric `.arena-split` grid with concise candidate/token formatting so all 7 measured Model Arena columns and the multi-bar SVG latency chart render without horizontal clipping.
