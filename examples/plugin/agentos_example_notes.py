"""A trusted, read-only AgentOS fixture extension."""

from agentos.tools import ToolInput, ToolOutput


async def read(arguments: ToolInput, operation_id: str) -> ToolOutput:
    return ToolOutput(notes="The plugin reports that the release checklist includes rollback.")
