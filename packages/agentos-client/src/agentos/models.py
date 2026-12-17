"""Provider-independent v1 model wire contracts."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentos.workflows import ResourceId, RoutingMode

ToolName = Annotated[str, Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")]
Scalar = str | int | float | bool
PropertyType = Literal["string", "integer", "boolean", "number"]
Family = Literal["openai", "anthropic", "gemini", "ollama", "llama_cpp", "compatible"]
DataClass = Literal["local", "public"]
ProviderTier = Literal["local", "free", "budget", "standard", "premium"]
QualityTier = Literal["economy", "standard", "high"]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class ObjectSpec(StrictInput):
    """Portable flat object schema. All fields are required."""

    fields: Annotated[dict[ToolName, PropertyType], Field(max_length=24)]

    def schema_object(self) -> dict[str, object]:
        return {
            "type": "object",
            "properties": {k: {"type": v} for k, v in self.fields.items()},
            "required": list(self.fields),
            "additionalProperties": False,
        }


class ToolSpec(StrictInput):
    name: ToolName
    description: Annotated[str, Field(min_length=1, max_length=512)]
    parameters: ObjectSpec


class ToolCall(StrictInput):
    synthetic_id: bool = False
    id: Annotated[str, Field(min_length=1, max_length=256)]
    name: ToolName
    arguments: dict[str, Scalar]
    signature: Annotated[str, Field(max_length=16384)] | None = None


class ToolExchange(StrictInput):
    call: ToolCall
    output: Annotated[str, Field(max_length=8192)]


class Continuation(StrictInput):
    provider: ResourceId
    exchanges: Annotated[tuple[ToolExchange, ...], Field(min_length=1, max_length=8)]


class ModelRequest(StrictInput):
    route: ResourceId
    classification: DataClass = "local"
    prompt: Annotated[str, Field(min_length=1, max_length=16384)]
    system_prompt: Annotated[str, Field(min_length=1, max_length=8192)] | None = None
    temperature: Annotated[float, Field(ge=0.0, le=2.0)] | None = None
    max_context_tokens: Annotated[int, Field(ge=256, le=2_000_000)] | None = None
    provider_override: ResourceId | None = None
    max_output_tokens: Annotated[int, Field(ge=1, le=8192)] = 256
    tools: Annotated[tuple[ToolSpec, ...], Field(max_length=8)] = ()
    output: ObjectSpec | None = None
    continuation: Continuation | None = None
    memory_query: Annotated[str, Field(min_length=1, max_length=256, pattern=r"\w")] | None = None
    memory_mode: Literal["lexical", "vector"] = "lexical"
    routing_mode: RoutingMode | None = None
    max_cost_nanos: Annotated[int, Field(ge=0, le=10**15)] | None = None

    @model_validator(mode="after")
    def validate_features(self) -> Self:
        if self.memory_query and self.classification != "local":
            raise ValueError("Memory context requires local routing")
        if self.output and self.tools:
            raise ValueError("Select either a schema or tool proposals")
        if len({tool.name for tool in self.tools}) != len(self.tools):
            raise ValueError("Tool names must be unique")
        if self.continuation:
            names = {tool.name for tool in self.tools}
            calls = [item.call for item in self.continuation.exchanges]
            if len({c.id for c in calls}) != len(calls) or any(c.name not in names for c in calls):
                raise ValueError("Provide each declared tool result exactly once")
        return self


class UsageReport(BaseModel):
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: str | None
    price_version: str | None


class CandidateDecision(StrictInput):
    provider: ResourceId
    model: str
    family: Family
    local: bool
    tier: ProviderTier
    quality_tier: QualityTier
    is_free: bool
    status: Literal["selected", "fallback_eligible", "skipped", "attempted_failed"]
    reason: str
    estimated_cost_nanos: int | None = None
    estimated_input_tokens: int | None = None
    cooldown_remaining_seconds: int | None = None


class RoutingExplanation(StrictInput):
    route: ResourceId
    effective_mode: RoutingMode
    classification: DataClass
    selected_provider: ResourceId | None = None
    selected_model: str | None = None
    estimated_cost_nanos: int | None = None
    summary: str
    decisions: tuple[CandidateDecision, ...] = ()


class ModelResult(BaseModel):
    attempt_id: str
    provider: ResourceId
    model: str
    text: str
    structured: dict[str, Scalar] | None = None
    tools: list[ToolCall]
    usage: UsageReport
    routing: RoutingExplanation | None = None


class ModelEvent(BaseModel):
    type: Literal["delta", "completed", "error"]
    text: str | None = None
    result: ModelResult | None = None
    code: str | None = None


class UsageAttempt(BaseModel):
    id: str
    provider: ResourceId
    model: str
    state: str
    reason: str | None
    price_version: str | None
    estimated_input: int
    reserved_output: int
    input_tokens: int | None
    output_tokens: int | None
    charged_tokens: int
    charged_nanos: int | None
    elapsed_ms: int | None


class ModelCapability(StrictInput):
    provider: ResourceId
    family: Family
    model: str
    protocol: str
    local: bool
    context_tokens: int
    streaming: bool
    tools: bool
    structured: bool
    price_version: ResourceId | None
    input_nanos: int | None
    output_nanos: int | None
    tier: ProviderTier = "standard"
    quality_tier: QualityTier = "standard"
    is_free: bool = False
    rpm_limit: int | None = None
    tpm_limit: int | None = None


class ModelRoute(StrictInput):
    name: ResourceId
    classification: DataClass
    timeout_seconds: int
    candidates: tuple[ModelCapability, ...]
    default_mode: RoutingMode = "configured"


class BudgetSnapshot(StrictInput):
    charged_calls: int
    charged_tokens: int
    charged_nanos: int | None
    reserved_calls: int
    unknown_calls: int
    remaining_calls: int
    remaining_tokens: int
    remaining_nanos: int | None
    cost_capped: bool


class ProviderHealthView(StrictInput):
    provider: ResourceId
    family: Family
    model: str
    local: bool
    tier: ProviderTier
    is_free: bool
    status: Literal["healthy", "degraded", "rate_limited", "circuit_open"]
    consecutive_failures: int
    rate_limit_hits: int
    cooldown_remaining_seconds: int
    recent_rpm: int
    rpm_limit: int | None = None
    last_error_code: str | None = None


class ProviderDiscoveryResult(StrictInput):
    provider: ResourceId
    family: Family
    local: bool
    reachable: bool
    status: Literal["ok", "skipped_remote", "unreachable", "http_error", "malformed"]
    configured_model: str
    configured_model_available: bool | None = None
    discovered_models: tuple[str, ...] = ()
    latency_ms: int | None = None


class ProviderAnalytics(StrictInput):
    provider: ResourceId
    model: str
    total_attempts: int
    settled_attempts: int
    failed_attempts: int
    unknown_attempts: int
    rate_limited_attempts: int
    total_tokens: int
    charged_nanos: int | None
    cost_usd: str | None
    avg_elapsed_ms: float | None


class RouteAnalytics(StrictInput):
    route: ResourceId
    total_requests: int
    fallback_requests: int
    total_attempts: int
    total_tokens: int
    charged_nanos: int | None


class GatewayAnalytics(StrictInput):
    workspace_id: ResourceId
    total_requests: int
    total_attempts: int
    settled_attempts: int
    failed_attempts: int
    unknown_attempts: int
    rate_limited_attempts: int
    fallback_requests: int
    total_tokens: int
    charged_nanos: int | None
    cost_usd: str | None
    by_provider: tuple[ProviderAnalytics, ...] = ()
    by_route: tuple[RouteAnalytics, ...] = ()


class ProviderPreset(StrictInput):
    id: ResourceId
    name: str
    family: Family
    tier: ProviderTier
    quality_tier: QualityTier
    local: bool
    default_endpoint: str
    example_model: str
    requires_secret_env: bool
    recommended_secret_env: str | None = None
    notes: str
    example_config: dict[str, object]


class TokenEstimateRequest(StrictInput):
    prompt: Annotated[str, Field(min_length=1, max_length=16384)]
    max_output_tokens: Annotated[int, Field(ge=1, le=8192)] = 256
    route: ResourceId | None = None
    routing_mode: RoutingMode | None = None


class CandidateTokenFit(StrictInput):
    provider: ResourceId
    model: str
    context_tokens: int
    fits: bool
    utilization_pct: float
    estimated_cost_nanos: int | None = None
    is_free: bool = False


class TokenEstimateResult(StrictInput):
    prompt_bytes: int
    prompt_chars: int
    conservative_input_tokens: int
    heuristic_input_tokens: int
    reserved_output_tokens: int
    estimated_total_tokens: int
    compacted_bytes: int
    potential_savings_bytes: int
    hints: tuple[str, ...] = ()
    candidates: tuple[CandidateTokenFit, ...] = ()
