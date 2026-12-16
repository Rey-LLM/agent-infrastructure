"""Reusable workflow templates and integrity-checked portable workflow bundles."""

from __future__ import annotations

from agentos.workflows import (
    Approval,
    FanOut,
    FixtureAgent,
    Join,
    PortableWorkflowBundle,
    Transform,
    WorkflowRevision,
    WorkflowSpec,
    WorkflowTemplate,
)

from agentos_server.workflow import InvalidWorkflow, WorkflowPlan, compile_workflow


def builtin_templates() -> list[WorkflowTemplate]:
    """Return verified, reusable workflow templates covering offline and gateway patterns."""
    return [
        WorkflowTemplate(
            id="release-review",
            name="Release Review (2 Parallel Agents + Join)",
            category="offline_review",
            description=(
                "Zero-credit offline starter: two specialist checklist agents evaluate release "
                "notes in parallel and merge findings via a fail-fast join."
            ),
            default_workflow_id="release-review",
            spec=WorkflowSpec(
                schema_version=1,
                max_model_calls=3,
                max_tool_calls=1,
                output="review",
                nodes=(
                    FixtureAgent(
                        kind="fixture_agent",
                        id="operator-checklist",
                        required_terms=("migration", "rollback"),
                    ),
                    FixtureAgent(
                        kind="fixture_agent",
                        id="user-checklist",
                        required_terms=("compatibility", "known issues"),
                    ),
                    Join(
                        kind="join",
                        id="review",
                        depends_on=("operator-checklist", "user-checklist"),
                        policy="fail_fast",
                    ),
                ),
            ),
        ),
        WorkflowTemplate(
            id="approval-publish",
            name="Approval-Gated Artifact Publish",
            category="approvals",
            description=(
                "Runs two parallel checks, pauses at a durable human approval gate, and "
                "publishes a SHA-256 verified workspace report only after explicit approval."
            ),
            requires_artifacts=True,
            default_workflow_id="publish-report",
            spec=WorkflowSpec(
                schema_version=1,
                max_model_calls=3,
                max_tool_calls=1,
                output="publisher",
                nodes=(
                    FixtureAgent(
                        kind="fixture_agent",
                        id="operator-checklist",
                        required_terms=("migration", "rollback"),
                    ),
                    FixtureAgent(
                        kind="fixture_agent",
                        id="user-checklist",
                        required_terms=("compatibility", "known issues"),
                    ),
                    Join(
                        kind="join",
                        id="review",
                        depends_on=("operator-checklist", "user-checklist"),
                    ),
                    Approval(
                        kind="approval",
                        id="publish-gate",
                        depends_on=("review",),
                        mode="durable",
                        action="publish_report",
                        ttl_seconds=3600,
                    ),
                    FixtureAgent(
                        kind="fixture_agent",
                        id="publisher",
                        depends_on=("publish-gate",),
                        tools=("publish_report",),
                        required_terms=("migration",),
                    ),
                ),
            ),
        ),
        WorkflowTemplate(
            id="memory-review",
            name="Memory-Augmented Review",
            category="memory",
            description=(
                "Retrieves private actor-scoped lexical memory before evaluating checklist "
                "terms, demonstrating explicit uncaptured-memory flags during offline replay."
            ),
            default_workflow_id="memory-review",
            spec=WorkflowSpec(
                schema_version=1,
                max_model_calls=2,
                max_tool_calls=0,
                output="memory-check",
                nodes=(
                    FixtureAgent(
                        kind="fixture_agent",
                        id="memory-check",
                        memory_query="rollback",
                        required_terms=("migration", "rollback"),
                    ),
                ),
            ),
        ),
        WorkflowTemplate(
            id="conditional-branch",
            name="Conditional Branch & Transform",
            category="branching",
            description=(
                "Invokes the native read_notes tool and routes findings down mutually exclusive "
                "any_missing / all_present transform branches merged by a collect join."
            ),
            default_workflow_id="conditional-review",
            spec=WorkflowSpec(
                schema_version=1,
                max_model_calls=2,
                max_tool_calls=1,
                output="final-join",
                nodes=(
                    FixtureAgent(
                        kind="fixture_agent",
                        id="audit",
                        tools=("read_notes",),
                        required_terms=("migration", "rollback"),
                    ),
                    Transform(
                        kind="transform",
                        id="missing-only",
                        depends_on=("audit",),
                        when="any_missing",
                        select="missing",
                    ),
                    Transform(
                        kind="transform",
                        id="present-only",
                        depends_on=("audit",),
                        when="all_present",
                        select="present",
                    ),
                    Join(
                        kind="join",
                        id="final-join",
                        depends_on=("missing-only", "present-only"),
                        policy="collect",
                    ),
                ),
            ),
        ),
        WorkflowTemplate(
            id="multi-agent-incident-triage",
            name="Multi-Agent Incident Triage (3 Specialists + Bounded Escalation)",
            category="multi_agent",
            description=(
                "Three specialist agents (security, operations, compatibility) collaborate in "
                "parallel, collect findings, filter missing gaps, enforce a fan-out bound, "
                "and pause for durable signoff before writing a verified triage brief."
            ),
            requires_artifacts=True,
            default_workflow_id="incident-triage",
            spec=WorkflowSpec(
                schema_version=1,
                max_model_calls=4,
                max_tool_calls=2,
                output="triage-brief",
                nodes=(
                    FixtureAgent(
                        kind="fixture_agent",
                        id="security-reviewer",
                        tools=("read_notes",),
                        required_terms=("migration", "rollback"),
                    ),
                    FixtureAgent(
                        kind="fixture_agent",
                        id="ops-reviewer",
                        required_terms=("migration", "recovery"),
                    ),
                    FixtureAgent(
                        kind="fixture_agent",
                        id="compat-reviewer",
                        required_terms=("compatibility", "known issues"),
                    ),
                    Join(
                        kind="join",
                        id="triage-join",
                        depends_on=("security-reviewer", "ops-reviewer", "compat-reviewer"),
                        policy="collect",
                    ),
                    Transform(
                        kind="transform",
                        id="missing-gaps",
                        depends_on=("triage-join",),
                        when="any_missing",
                        select="missing",
                    ),
                    FanOut(
                        kind="fan_out",
                        id="bounded-actions",
                        depends_on=("missing-gaps",),
                        max_items=8,
                    ),
                    Approval(
                        kind="approval",
                        id="triage-signoff",
                        depends_on=("bounded-actions",),
                        mode="durable",
                        action="publish_report",
                        ttl_seconds=3600,
                    ),
                    FixtureAgent(
                        kind="fixture_agent",
                        id="triage-brief",
                        depends_on=("triage-signoff",),
                        tools=("publish_report",),
                        required_terms=("migration",),
                    ),
                ),
            ),
        ),
        WorkflowTemplate(
            id="free-gateway-review",
            name="Free & Local Model Gateway Review",
            category="model_gateway",
            description=(
                "Executes a workflow agent through the Free & Budget Model Gateway using "
                "routing_mode='free_only' (local Ollama/llama.cpp or declared zero-cost free tier)."
            ),
            requires_gateway=True,
            default_workflow_id="free-gateway-review",
            spec=WorkflowSpec(
                schema_version=1,
                max_model_calls=2,
                max_tool_calls=0,
                output="gateway-agent",
                nodes=(
                    FixtureAgent(
                        kind="fixture_agent",
                        id="gateway-agent",
                        required_terms=("migration", "compatibility"),
                        model_route="free-review",
                        routing_mode="free_only",
                    ),
                ),
            ),
        ),
    ]


def export_workflow_bundle(revision: WorkflowRevision) -> PortableWorkflowBundle:
    """Create a self-contained, integrity-hashed portable workflow bundle."""
    plan = compile_workflow(revision.spec)
    tools: list[str] = []
    routes: list[str] = []
    requires_approval = False
    for node in revision.spec.nodes:
        if isinstance(node, FixtureAgent):
            tools.extend(node.tools)
            if node.model_route:
                routes.append(node.model_route)
        elif isinstance(node, Approval) and node.mode == "durable":
            requires_approval = True
    return PortableWorkflowBundle(
        bundle_version=1,
        workflow_id=revision.workflow_id,
        revision=plan.revision,
        sha256=plan.revision,
        required_tools=tuple(sorted(set(tools))),
        required_model_routes=tuple(sorted(set(routes))),
        requires_approval=requires_approval,
        spec=revision.spec,
    )


def verify_workflow_bundle(bundle: PortableWorkflowBundle) -> WorkflowPlan:
    """Compile and cryptographically verify a portable workflow bundle before import."""
    plan = compile_workflow(bundle.spec)
    if bundle.sha256 != plan.revision or bundle.revision != plan.revision:
        raise InvalidWorkflow(
            "bundle_digest_mismatch",
            "Portable workflow bundle digest does not match compiled specification",
        )
    canonical = export_workflow_bundle(
        WorkflowRevision(workflow_id=bundle.workflow_id, revision=plan.revision, spec=bundle.spec)
    )
    if (
        bundle.required_tools != canonical.required_tools
        or bundle.required_model_routes != canonical.required_model_routes
        or bundle.requires_approval != canonical.requires_approval
    ):
        raise InvalidWorkflow(
            "bundle_metadata_mismatch",
            "Portable workflow requirements differ from the specification",
        )
    return plan
