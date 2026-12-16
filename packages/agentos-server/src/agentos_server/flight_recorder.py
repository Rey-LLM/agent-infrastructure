"""Read-only execution flight recorder, failure diagnosis, and token preflight estimator."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from agentos.models import CandidateTokenFit, TokenEstimateRequest, TokenEstimateResult
from agentos.recovery import FlightRecorderBundle, NodeDiagnostic, RunDiagnosis
from agentos.runs import StepView
from sqlalchemy.ext.asyncio import AsyncConnection

from agentos_server.broker import inspect_tools
from agentos_server.observability import TraceRepository
from agentos_server.providers.gateway import ModelGateway
from agentos_server.recovery import CheckpointRepository, RecoveryError
from agentos_server.run_repository import RunRepository
from agentos_server.scheduler import RunKey, now_ms
from agentos_server.security import ApprovalRepository
from agentos_server.workflow_repository import WorkflowRepository


def _categorize_error(error_code: str | None, status: str) -> tuple[str, list[str]]:
    if status == "succeeded":
        return "healthy", ["Run completed cleanly. Use Offline Replay to verify determinism."]
    if status == "waiting_approval":
        return (
            "approval_pending",
            [
                "Review the pending approval action and submit approve or deny via "
                "/api/v1/approvals/{approval_id}/decision or the Approvals tab."
            ],
        )
    if status == "cancelled":
        return (
            "cancelled",
            [
                "Run was cancelled before completion. Fork from the latest clean checkpoint "
                "or submit a fresh run if you want to resume work."
            ],
        )
    if status in {"queued", "running"}:
        return "in_progress", ["Run is still executing. Wait for terminal status to diagnose."]

    code = error_code or "unknown_failure"
    if code == "approval_denied":
        return (
            "approval_denied",
            [
                "Human reviewer denied the approval gate. No downstream write tool ran.",
                "Inspect the denial reason in Approvals and fork from a pre-gate checkpoint "
                "after addressing reviewer feedback.",
            ],
        )
    if code == "approval_expired":
        return (
            "approval_expired",
            [
                "The durable approval TTL elapsed before a decision was recorded.",
                "Fork from the pre-approval checkpoint or raise ttl_seconds on the approval node.",
            ],
        )
    if code == "approval_unavailable":
        return (
            "approval_closed",
            [
                "Approval node uses fail-closed mode='closed'. Switch the node to "
                "mode='durable' if you want human-in-the-loop review."
            ],
        )
    if code == "gateway_unavailable":
        return (
            "gateway_unavailable",
            [
                "Workflow node specifies model_route, but the server started without "
                "--enable-gateway. Restart with --enable-gateway and a private gateway.json."
            ],
        )
    if code.startswith("model_"):
        sub = code.removeprefix("model_")
        if sub in {"budget_exhausted", "unpriced_route", "unpriced_not_free"}:
            return (
                "model_budget_policy",
                [
                    f"Model gateway blocked dispatch ({sub}). Check GET /api/v1/models/budget "
                    "and POST /api/v1/models/explain before retrying.",
                    "In free_only mode, every eligible candidate must declare explicit zero "
                    "pricing (input_nanos=0, output_nanos=0).",
                ],
            )
        if sub in {"rate_limited", "circuit_open", "unavailable", "connect_failure"}:
            return (
                "model_availability",
                [
                    f"Model provider was unavailable or rate-limited ({sub}). Inspect "
                    "GET /api/v1/models/health and add a local Ollama or llama.cpp fallback."
                ],
            )
        return (
            "model_error",
            [
                f"Gateway execution failed with {sub}. Run POST /api/v1/models/explain to "
                "verify route policy, context window, and structured output support."
            ],
        )
    if code in {"tool_denied", "tool_revoked", "schema_drift"}:
        return (
            "tool_policy",
            [
                f"Tool dispatch failed ({code}). Inspect GET /api/v1/tools and verify tool "
                "activation, --enable-artifacts, or pinned tool_revision digests."
            ],
        )
    if code == "step_timeout":
        return (
            "step_timeout",
            [
                "Step exceeded its execution deadline. Check local provider latency or split "
                "heavy steps into smaller parallel branches."
            ],
        )
    if code == "fan_out_limit":
        return (
            "fan_out_limit",
            [
                "Upstream findings exceeded the fan_out node's max_items bound. Raise "
                "max_items or filter upstream findings with a transform node."
            ],
        )
    return (
        "execution_error",
        [
            f"Inspect step attempts and trace spans for error '{code}', then fork from the "
            "latest successful checkpoint after fixing the workflow or environment."
        ],
    )


async def diagnose_run(db: AsyncConnection, workspace_id: str, run_id: str) -> RunDiagnosis:
    """Build a read-only, workspace-scoped root-cause diagnosis from committed run data."""
    run = await RunRepository(db, workspace_id).get(run_id)
    if run is None:
        raise RecoveryError("not_found", "Run not found", 404)
    pinned = await WorkflowRepository(db, workspace_id).get(run.workflow_id, run.revision)
    if pinned is None:
        raise RecoveryError("workflow_not_found", "Workflow revision not found", 404)

    key = RunKey(workspace_id, run_id)
    steps: list[StepView] = await key.inspect(db)
    tools = await inspect_tools(db, key)
    checkpoints = await CheckpointRepository(db, workspace_id).list_for_run(run_id)
    run_approvals = [
        item for item in await ApprovalRepository(db, workspace_id).list() if item.run_id == run_id
    ]

    kind_by_node = {node.id: node.kind for node in pinned.spec.nodes}
    tool_state_by_node: dict[str, str] = {}
    for op in tools:
        tool_state_by_node[op.node_id] = op.state
    checkpoint_nodes = {cp.node_id for cp in checkpoints}

    timeline: list[NodeDiagnostic] = []
    first_failing_node: str | None = None
    first_error_code: str | None = None
    total_duration_ms = 0
    total_attempts = 0
    retried_steps = 0
    total_model_calls = 0
    total_tool_calls = 0

    for step in steps:
        att_count = len(step.attempts)
        total_attempts += att_count
        if att_count > 1:
            retried_steps += 1
        step_dur = 0
        for att in step.attempts:
            total_model_calls += att.model_calls
            total_tool_calls += att.tool_calls
            if att.finished_at is not None:
                step_dur += max(0, att.finished_at - att.started_at)
        total_duration_ms += step_dur
        if step.status == "failed" and first_failing_node is None:
            first_failing_node = step.node_id
            first_error_code = step.error_code
        timeline.append(
            NodeDiagnostic(
                node_id=step.node_id,
                kind=kind_by_node.get(step.node_id, "unknown"),
                status=step.status,
                attempts=att_count,
                duration_ms=step_dur,
                error_code=step.error_code,
                tool_state=tool_state_by_node.get(step.node_id),
                has_checkpoint=step.node_id in checkpoint_nodes,
            )
        )

    effective_error = first_error_code or run.error_code
    root_category, remediations = _categorize_error(effective_error, run.status)
    pending_approvals = tuple(a.id for a in run_approvals if a.status == "pending")

    # Recommend the latest checkpoint captured BEFORE the failing node (or latest succeeded).
    recommended_cp: str | None = None
    for cp in reversed(checkpoints):
        if cp.status == "succeeded" and cp.node_id != first_failing_node:
            recommended_cp = cp.id
            break
    if recommended_cp and run.status in {"failed", "cancelled"}:
        remediations.append(
            f"Safe fork point available: checkpoint {recommended_cp[:12]} "
            "(preserves closed successful prefix and requires fresh approvals)."
        )

    outcome: Literal["healthy", "failed", "waiting_approval", "cancelled", "active"]
    if run.status == "succeeded":
        outcome = "healthy"
        summary = (
            f"Run '{run.workflow_id}' succeeded across {len(steps)} step(s) "
            f"({total_attempts} attempt(s), {total_duration_ms} ms total)."
        )
    elif run.status == "waiting_approval":
        outcome = "waiting_approval"
        summary = (
            f"Run '{run.workflow_id}' is paused waiting for {len(pending_approvals)} "
            "durable approval decision(s)."
        )
    elif run.status == "cancelled":
        outcome = "cancelled"
        summary = f"Run '{run.workflow_id}' was cancelled after {total_attempts} attempt(s)."
    elif run.status == "failed":
        outcome = "failed"
        node_desc = first_failing_node or "unknown node"
        summary = (
            f"Run '{run.workflow_id}' failed at node '{node_desc}' with "
            f"'{effective_error or 'unknown_error'}' (category: {root_category})."
        )
    else:
        outcome = "active"
        summary = f"Run '{run.workflow_id}' is currently {run.status}."

    return RunDiagnosis(
        run_id=run.id,
        workflow_id=run.workflow_id,
        revision=run.revision,
        status=run.status,
        outcome=outcome,
        root_cause_category=root_category,
        first_failing_node=first_failing_node,
        first_error_code=effective_error,
        total_duration_ms=total_duration_ms,
        total_attempts=total_attempts,
        retried_steps=retried_steps,
        total_model_calls=total_model_calls,
        total_tool_calls=total_tool_calls,
        pending_approvals=pending_approvals,
        recommended_fork_checkpoint_id=recommended_cp,
        summary=summary,
        remediations=tuple(remediations),
        node_timeline=tuple(timeline),
    )


async def build_flight_recorder(
    db: AsyncConnection, workspace_id: str, run_id: str
) -> FlightRecorderBundle:
    """Assemble a sanitized, content-hashed flight recorder bundle for offline debugging."""
    diagnosis = await diagnose_run(db, workspace_id, run_id)
    run_repo = RunRepository(db, workspace_id)
    run = await run_repo.get(run_id)
    assert run is not None
    pinned = await WorkflowRepository(db, workspace_id).get(run.workflow_id, run.revision)
    assert pinned is not None

    key = RunKey(workspace_id, run_id)
    steps = tuple(await key.inspect(db))
    events = tuple(await run_repo.events(run_id))
    tools = tuple(await inspect_tools(db, key))
    run_approvals = tuple(
        item for item in await ApprovalRepository(db, workspace_id).list() if item.run_id == run_id
    )
    checkpoints = tuple(await CheckpointRepository(db, workspace_id).list_for_run(run_id))
    traces = tuple(await TraceRepository(db, workspace_id).list_spans(run_id=run_id, limit=500))
    exported_at = await now_ms(db)

    payload_for_hash = {
        "bundle_version": 1,
        "workspace_id": workspace_id,
        "run": run.model_dump(mode="json"),
        "workflow_spec": pinned.spec.model_dump(mode="json", exclude_defaults=True),
        "diagnosis": diagnosis.model_dump(mode="json"),
        "steps": [s.model_dump(mode="json") for s in steps],
        "events": [e.model_dump(mode="json") for e in events],
        "tools": [t.model_dump(mode="json") for t in tools],
        "approvals": [a.model_dump(mode="json") for a in run_approvals],
        "checkpoints": [c.model_dump(mode="json") for c in checkpoints],
        "traces": [t.model_dump(mode="json") for t in traces],
    }
    canonical = json.dumps(payload_for_hash, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    return FlightRecorderBundle(
        bundle_version=1,
        exported_at=exported_at,
        workspace_id=workspace_id,
        sha256=digest,
        run=run,
        workflow_spec=pinned.spec,
        diagnosis=diagnosis,
        steps=steps,
        events=events,
        tools=tools,
        approvals=run_approvals,
        checkpoints=checkpoints,
        traces=traces,
    )


def estimate_tokens(
    request: TokenEstimateRequest, gateway: ModelGateway | None = None
) -> TokenEstimateResult:
    """Estimate conservative & heuristic token usage and suggest prompt compaction savings."""
    raw = request.prompt
    prompt_bytes = len(raw.encode("utf-8"))
    prompt_chars = len(raw)
    conservative_input = prompt_bytes + 64
    heuristic_input = max(1, (prompt_chars + 3) // 4)
    estimated_total = conservative_input + request.max_output_tokens

    hints: list[str] = []
    compacted = raw
    # Check if prompt is pretty-printed JSON that can be safely minified.
    stripped = raw.strip()
    if stripped.startswith(("{", "[")) and stripped.endswith(("}", "]")):
        try:
            parsed = json.loads(stripped)
            minified = json.dumps(parsed, separators=(",", ":"), ensure_ascii=False)
            if len(minified.encode("utf-8")) < prompt_bytes:
                compacted = minified
                hints.append("Minifying embedded JSON removes indentation and reduces token holds.")
        except (ValueError, RecursionError):
            pass
    if compacted == raw:
        compacted = re.sub(r"[ \t]+", " ", raw)
        compacted = re.sub(r"\n{3,}", "\n\n", compacted).strip()

    compacted_bytes = len(compacted.encode("utf-8"))
    savings = max(0, prompt_bytes - compacted_bytes)
    if savings >= 32 and compacted != raw and not hints:
        hints.append(
            f"Collapsing redundant whitespace saves ~{savings} bytes before gateway reservation."
        )

    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(lines) >= 6 and len(set(lines)) < len(lines):
        dups = len(lines) - len(set(lines))
        hints.append(f"Detected {dups} duplicate non-empty line(s); deduplicating cuts input cost.")
    if request.max_output_tokens >= 2048:
        hints.append(
            "High max_output_tokens increases worst-case budget holds; lower it when structured "
            "or concise responses suffice."
        )
    if not hints:
        hints.append("Prompt is compact and well-bounded for local and free-tier context windows.")

    candidates: list[CandidateTokenFit] = []
    if gateway is not None:
        if request.route and request.route in gateway.config.routes:
            aliases = list(dict.fromkeys(gateway.config.routes[request.route].candidates))
        else:
            aliases = sorted(gateway.config.providers)
        for alias in aliases:
            prov = gateway.config.providers[alias]
            fits = estimated_total <= prov.context_tokens
            util = round(min(100.0, (estimated_total / prov.context_tokens) * 100.0), 2)
            est_cost = (
                prov.price.cost(conservative_input, request.max_output_tokens)
                if prov.price is not None
                else None
            )
            candidates.append(
                CandidateTokenFit(
                    provider=alias,
                    model=prov.model,
                    context_tokens=prov.context_tokens,
                    fits=fits,
                    utilization_pct=util,
                    estimated_cost_nanos=est_cost,
                    is_free=prov.is_free,
                )
            )

    return TokenEstimateResult(
        prompt_bytes=prompt_bytes,
        prompt_chars=prompt_chars,
        conservative_input_tokens=conservative_input,
        heuristic_input_tokens=heuristic_input,
        reserved_output_tokens=request.max_output_tokens,
        estimated_total_tokens=estimated_total,
        compacted_bytes=compacted_bytes,
        potential_savings_bytes=savings,
        hints=tuple(hints),
        candidates=tuple(candidates),
    )
