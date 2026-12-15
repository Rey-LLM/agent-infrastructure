"""Provider-independent v1 model wire contracts."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentos.workflows import ResourceId

ToolName = Annotated[str, Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")]
Scalar = str | int | float | bool
PropertyType = Literal["string", "integer", "boolean", "number"]
Family = Literal["openai", "anthropic", "gemini", "ollama", "compatible"]
DataClass = Literal["local", "public"]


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
    max_output_tokens: Annotated[int, Field(ge=1, le=8192)] = 256
    tools: Annotated[tuple[ToolSpec, ...], Field(max_length=8)] = ()
    output: ObjectSpec | None = None
    continuation: Continuation | None = None
    memory_query: Annotated[str, Field(min_length=1, max_length=256, pattern=r"\w")] | None = None
    memory_mode: Literal["lexical", "vector"] = "lexical"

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


class ModelResult(BaseModel):
    attempt_id: str
    provider: ResourceId
    model: str
    text: str
    structured: dict[str, Scalar] | None = None
    tools: list[ToolCall]
    usage: UsageReport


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


class ModelRoute(StrictInput):
    name: ResourceId
    classification: DataClass
    timeout_seconds: int
    candidates: tuple[ModelCapability, ...]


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
