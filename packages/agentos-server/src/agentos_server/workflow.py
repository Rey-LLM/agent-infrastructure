"""Compile bounded v1 fixture workflows or reject the specification."""

import hashlib
import json
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter

from agentos.workflows import FixtureAgent, Join, WorkflowSpec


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
    dependencies = {
        node.id: node.depends_on if isinstance(node, Join) else () for node in spec.nodes
    }
    if len(dependencies) != len(spec.nodes):
        raise InvalidWorkflow("duplicate_node", "Workflow node IDs must be unique")
    if spec.output not in dependencies:
        raise InvalidWorkflow("unknown_output", "Workflow output must name a declared node")
    for parents in dependencies.values():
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
    if calls > spec.max_model_calls:
        raise InvalidWorkflow("model_budget", "Workflow exceeds its declared model call limit")

    canonical = json.dumps(
        spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    digest = hashlib.sha256(canonical.encode("ascii")).hexdigest()
    return WorkflowPlan(digest, canonical, order)
