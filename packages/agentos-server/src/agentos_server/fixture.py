"""Execute the bounded, in-process release review fixture."""

from agentos.runs import Finding, FixtureResult
from agentos.workflows import FixtureAgent, WorkflowSpec

from agentos_server.workflow import InvalidWorkflow, compile_workflow

# Deliberately leaves rollback and known issues absent, so the fixture has both outcomes.
RELEASE_NOTES = "This migration adds workflow revisions. API compatibility is maintained."


def execute_fixture(spec: WorkflowSpec, revision: str) -> FixtureResult:
    plan = compile_workflow(spec)
    if plan.revision != revision:
        raise InvalidWorkflow("revision_mismatch", "Stored workflow does not match its revision")
    nodes = {node.id: node for node in spec.nodes}
    findings: dict[str, list[Finding]] = {}
    model_calls = 0
    document = RELEASE_NOTES.casefold()
    for node_id in plan.execution_order:
        node = nodes[node_id]
        if isinstance(node, FixtureAgent):
            model_calls += 1
            findings[node_id] = [
                Finding(agent_id=node.id, term=term, present=term.casefold() in document)
                for term in node.required_terms
            ]
        else:
            # Deduplicate shared ancestors while preserving declared join order.
            joined = {
                (finding.agent_id, finding.term): finding
                for parent in node.depends_on
                for finding in findings[parent]
            }
            findings[node_id] = list(joined.values())
    return FixtureResult(findings=findings[spec.output], model_calls=model_calls)
