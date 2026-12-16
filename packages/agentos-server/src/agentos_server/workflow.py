"""Compile bounded v1 fixture workflows or reject the specification."""

import hashlib
import json
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter

from agentos.workflows import Approval, FixtureAgent, Join, WorkflowSpec


class InvalidWorkflow(ValueError):
    def __init__(self, code: str, title: str) -> None:
        super().__init__(title)
        self.code = code
        self.title = title


@dataclass(frozen=True)
class WorkflowPlan:
    revision: str
    canonical_spec: str
    execution_order: tuple[str, ...]


def compile_workflow(spec: WorkflowSpec) -> WorkflowPlan:
    dependencies = {node.id: node.depends_on for node in spec.nodes}
    if len(dependencies) != len(spec.nodes):
        raise InvalidWorkflow("duplicate_node", "Workflow node IDs must be unique")
    if spec.output not in dependencies:
        raise InvalidWorkflow("unknown_output", "Workflow output must name a declared node")
    for node in spec.nodes:
        if isinstance(node, FixtureAgent) and node.routing_mode and not node.model_route:
            raise InvalidWorkflow(
                "invalid_model_route", "Setting routing_mode requires a model_route"
            )
        if isinstance(node, FixtureAgent) and node.tool_revision and not node.tools:
            raise InvalidWorkflow("invalid_tool_pin", "A tool revision requires a declared tool")
        if (
            isinstance(node, FixtureAgent)
            and node.tools
            and node.tools[0].startswith(("plugin_", "mcp_"))
            and not node.tool_revision
        ):
            raise InvalidWorkflow(
                "missing_tool_pin", "Pin the approved plugin or MCP tool revision"
            )
        parents = node.depends_on
        if isinstance(node, Join) and len(parents) < 2:
            raise InvalidWorkflow("invalid_join", "A join requires at least two parents")
        if not isinstance(node, (Join, FixtureAgent)) and len(parents) != 1:
            raise InvalidWorkflow("invalid_input", "This node requires one input")
        if node.when != "always" and not parents:
            raise InvalidWorkflow("invalid_predicate", "A predicate requires an input")
        if len(set(parents)) != len(parents):
            raise InvalidWorkflow("duplicate_dependency", "Join dependencies must be unique")
        if any(parent not in dependencies for parent in parents):
            raise InvalidWorkflow(
                "unknown_dependency", "Join dependencies must name declared nodes"
            )

    try:
        order = tuple(TopologicalSorter(dependencies).static_order())
    except CycleError:
        raise InvalidWorkflow("cyclic_workflow", "Workflow graph must be acyclic") from None
    needed = {spec.output}
    for node_id in reversed(order):
        if node_id in needed:
            needed.update(dependencies[node_id])
    if len(needed) != len(dependencies):
        raise InvalidWorkflow("unused_node", "Every node must contribute to the workflow output")
    calls = sum(isinstance(node, FixtureAgent) for node in spec.nodes)
    tools = sum(len(node.tools) for node in spec.nodes if isinstance(node, FixtureAgent))
    if tools > spec.max_tool_calls:
        raise InvalidWorkflow("tool_budget", "Workflow exceeds its declared tool call limit")
    if calls > spec.max_model_calls:
        raise InvalidWorkflow("model_budget", "Workflow exceeds its declared model call limit")

    by_id = {node.id: node for node in spec.nodes}
    for node in spec.nodes:
        if isinstance(node, FixtureAgent) and "publish_report" in node.tools:
            visited: set[str] = set()
            stack = list(node.depends_on)
            has_approval = False
            while stack:
                current = stack.pop()
                if current in visited:
                    continue
                visited.add(current)
                parent = by_id[current]
                if isinstance(parent, Approval) and parent.mode == "durable":
                    has_approval = True
                    break
                stack.extend(parent.depends_on)
            if not has_approval:
                raise InvalidWorkflow(
                    "approval_required",
                    "publish_report requires a durable approval ancestor",
                )

    canonical = json.dumps(
        spec.model_dump(mode="json", exclude_defaults=True),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    digest = hashlib.sha256(canonical.encode("ascii")).hexdigest()
    return WorkflowPlan(digest, canonical, order)
