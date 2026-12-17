"""AgentOS v1 Model Arena comparison and optimization contracts."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, model_validator

from agentos.models import ObjectSpec, Scalar, StrictInput, ToolCall, ToolSpec
from agentos.workflows import ResourceId, RoutingMode


class ArenaCandidateSpec(StrictInput):
    label: Annotated[str, Field(min_length=1, max_length=64, pattern=r"\S")]
    route: ResourceId
    provider: ResourceId | None = None
    routing_mode: RoutingMode = "free_only"


class ArenaRunRequest(StrictInput):
    name: Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S")] = "model-comparison"
    prompt: Annotated[str, Field(min_length=1, max_length=16384, pattern=r"\S")]
    system_prompt: Annotated[str, Field(min_length=1, max_length=4096)] | None = None
    candidates: Annotated[tuple[ArenaCandidateSpec, ...], Field(min_length=1, max_length=6)]
    max_output_tokens: Annotated[int, Field(ge=16, le=4096)] = 256
    temperature: Annotated[float, Field(ge=0.0, le=2.0)] | None = None
    structured_output: ObjectSpec | None = None
    tools: Annotated[tuple[ToolSpec, ...], Field(max_length=8)] = ()
    expected_terms: (
        Annotated[
            dict[Annotated[str, Field(min_length=1, max_length=80)], bool], Field(max_length=16)
        ]
        | None
    ) = None
    authorize_paid: bool = False
    max_cost_nanos_per_candidate: Annotated[int, Field(ge=0, le=10**15)] | None = 0

    @model_validator(mode="after")
    def validate_arena(self) -> Self:
        if self.structured_output is not None and self.tools:
            raise ValueError("Choose either structured_output or tools for an Arena comparison")
        labels = [c.label for c in self.candidates]
        if len(set(labels)) != len(labels):
            raise ValueError("Arena candidate labels must be unique")
        if self.expected_terms is not None and not self.expected_terms:
            raise ValueError("expected_terms must not be empty when provided")
        return self


class ArenaCandidateResult(BaseModel):
    label: str
    route: ResourceId
    provider: str | None = None
    model: str | None = None
    routing_mode: RoutingMode
    local: bool | None = None
    is_free: bool | None = None
    status: Literal["succeeded", "failed", "blocked"]
    error_code: str | None = None
    attempt_id: str | None = None
    latency_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cost_nanos: int | None = None
    cost_usd: str | None = None
    structured_valid: bool | None = None
    structured_output: dict[str, Scalar] | None = None
    tool_calls_count: int = 0
    tool_calls_valid: bool | None = None
    tool_calls: list[ToolCall] = []
    eval_score: float | None = None
    eval_passed: bool | None = None
    eval_details: dict[str, bool] | None = None
    output_text: str = ""


class ArenaRunView(BaseModel):
    id: str
    workspace_id: ResourceId
    actor_id: str
    name: str
    task_prompt: str
    paid_authorized: bool
    created_at: int
    results: list[ArenaCandidateResult] = []
