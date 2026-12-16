# Durable approvals, workspace artifacts, and sandbox policy

AgentOS separates untrusted model/agent execution from privileged side effects using durable approvals, effect-class policies, and a fail-closed sandbox boundary.

## Durable workflow approvals

Workflows may declare `Approval` nodes:

- `mode: "closed"` (default): fails closed (`approval_unavailable`) unless a caller supplies an explicit in-process policy.
- `mode: "durable"`: suspends the node (`waiting_approval`), creates a workspace-scoped approval request with a bounded TTL (`ttl_seconds`, 1–86400), and emits `approval.requested`. Pending approvals survive server restarts.

Authenticated workspace principals inspect and settle requests via:

- `GET /api/v1/approvals` (optional `?status=pending|approved|denied|expired|cancelled`)
- `GET /api/v1/approvals/{approval_id}`
- `POST /api/v1/approvals/{approval_id}/decision` with `{"decision": "approve" | "deny", "reason": "..."}`

Every decision acquires the run lock, validates workspace scope and expiration, writes an immutable audit record, emits `approval.approved` or `approval.denied`, and resumes the workflow.

## Approval-gated workspace artifacts

Start the server with `agentos serve --enable-artifacts` to register the `publish_report` tool (`effect: "workspace_artifact"`). The workflow compiler requires every `publish_report` step to have a durable `Approval` ancestor. At both dispatch and receipt commit, the broker re-verifies a settled `approved` record in SQL before writing an immutable, SHA-256-hashed JSON artifact deduplicated by logical `operation_id`.

Inspect published artifacts via `GET /api/v1/artifacts` and `GET /api/v1/artifacts/{artifact_id}`.

## Fail-closed sandbox boundary

Untrusted execution uses `PolicyEnforcedSandbox` with bounded CPU, memory, timeout, disabled network egress, and an explicit command allowlist. Query `GET /api/v1/sandbox/status` to inspect backend availability. On Windows and unprovisioned hosts, sandbox execution always fails closed with `sandbox_unavailable` without spawning host processes.

On a disposable Linux host with bubblewrap and util-linux installed, run `uv run --locked --all-packages pytest -q tests/integration/test_linux_isolation.py` as a non-root user. The test accepts no untrusted program. It verifies the generated isolation arguments with a fixed Python probe and per-process limits. Runtime execution remains disabled on every platform, including hosts where this test passes. The remaining gates are in the [threat model](threat-model.md).
