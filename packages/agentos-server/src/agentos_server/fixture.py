"""Pure node evaluation. The worker owns deadlines, retries and durable authorization."""

from typing import Protocol

from agentos.runs import Finding, FixtureResult
from agentos.tools import ToolOutput
from agentos.workflows import Approval, FanOut, FixtureAgent, Node, Transform

RELEASE_NOTES = "This migration adds workflow revisions. API compatibility is maintained."


class StepFailure(Exception):
    def __init__(self, code: str, *, retryable: bool = False) -> None:
        self.code = code
        self.retryable = retryable


class FixtureModel(Protocol):
    async def review(self, agent: FixtureAgent, notes: str) -> list[Finding]: ...


class ApprovalPolicy(Protocol):
    def authorized(self, node: Approval) -> bool: ...


class ClosedApprovals:
    def authorized(self, node: Approval) -> bool:
        return False


class ChecklistModel:
    async def review(self, agent: FixtureAgent, notes: str) -> list[Finding]:
        document = notes.casefold()
        return [
            Finding(agent_id=agent.id, term=term, present=term.casefold() in document)
            for term in agent.required_terms
        ]


async def evaluate(
    node: Node,
    inputs: list[FixtureResult],
    model: FixtureModel,
    remaining_tools: int,
    approvals: ApprovalPolicy | None = None,
    *,
    memory: tuple[str, ...] = (),
    tool_output: ToolOutput | None = None,
) -> FixtureResult:
    if isinstance(node, Approval) and (approvals is None or not approvals.authorized(node)):
        raise StepFailure("approval_unavailable")
    if isinstance(node, FixtureAgent):
        if node.tools and (remaining_tools < 1 or tool_output is None):
            raise StepFailure("tool_denied")
        notes = tool_output.notes if tool_output is not None else RELEASE_NOTES
        if node.memory_query:
            notes = "\n".join((notes, *memory))
        findings = await model.review(node, notes)
        if tuple(item.term for item in findings) != node.required_terms or any(
            item.agent_id != node.id for item in findings
        ):
            raise StepFailure("invalid_model_output")
        return FixtureResult(findings=findings, model_calls=1, tool_calls=len(node.tools))

    # Merge shared ancestors once in the declared order.
    merged = {(item.agent_id, item.term): item for parent in inputs for item in parent.findings}
    items = list(merged.values())
    if isinstance(node, Transform):
        items = [item for item in items if item.present == (node.select == "present")]
    if isinstance(node, FanOut) and len(items) > node.max_items:
        raise StepFailure("fan_out_limit")
    errors = {key: value for parent in inputs for key, value in parent.failures.items()}
    return FixtureResult(findings=items, model_calls=0, failures=errors)
