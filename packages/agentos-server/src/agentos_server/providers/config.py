"""Trusted operator configuration, routing policy metadata, and data boundaries."""

import ipaddress
import re
from typing import Annotated, Self
from urllib.parse import urlsplit

from agentos.models import (
    DataClass,
    Family,
    ModelCapability,
    ModelRoute,
    ProviderPreset,
    ProviderTier,
    QualityTier,
    StrictInput,
)
from agentos.workflows import ResourceId, RoutingMode
from pydantic import Field, ValidationError, model_validator

from agentos_server.profile import LocalProfile, LocalProfileError, _check_owned

DEFAULTS = {
    "openai": "https://api.openai.com/v1/responses",
    "anthropic": "https://api.anthropic.com/v1/messages",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models",
    "ollama": "http://127.0.0.1:11434/api/chat",
    "llama_cpp": "http://127.0.0.1:8080/v1/chat/completions",
}
PROTOCOLS = {
    "openai": "v1/responses",
    "anthropic": "v1/messages (2023-06-01)",
    "gemini": "v1beta/generateContent",
    "ollama": "api/chat",
    "llama_cpp": "llama.cpp chat/completions",
    "compatible": "chat/completions",
}
Rate = Annotated[int, Field(ge=0, le=1_000_000_000)]


class ProviderError(Exception):
    def __init__(
        self,
        code: str,
        *,
        retryable: bool = False,
        rejected: bool = False,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.rejected = rejected
        self.retry_after_seconds = retry_after_seconds


class Price(StrictInput):
    version: ResourceId
    input_nanos: Rate
    output_nanos: Rate

    def cost(self, inputs: int, outputs: int) -> int:
        return inputs * self.input_nanos + outputs * self.output_nanos


class Provider(StrictInput):
    family: Family
    model: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")]
    endpoint: Annotated[str, Field(max_length=512)] | None = None
    secret_env: Annotated[str, Field(pattern=r"^AGENTOS_KEY_[A-Z0-9_]{1,64}$")] | None = None
    context_tokens: Annotated[int, Field(ge=128, le=2_000_000)]
    price: Price | None = None
    tools: bool = False
    structured: bool = False
    streaming: bool = True
    tier: ProviderTier | None = None
    quality_tier: QualityTier = "standard"
    rpm_limit: Annotated[int, Field(ge=1, le=100_000)] | None = None
    tpm_limit: Annotated[int, Field(ge=128, le=100_000_000)] | None = None

    @property
    def effective_tier(self) -> ProviderTier:
        if self.tier is not None:
            return self.tier
        return "local" if self.local else "standard"

    @property
    def is_free(self) -> bool:
        """True only with explicit zero pricing AND local or declared free-tier status.

        Unknown pricing (price is None) is never treated as free.
        """
        return (
            self.price is not None
            and self.price.input_nanos == 0
            and self.price.output_nanos == 0
            and (self.local or self.effective_tier == "free")
        )

    def capability(self, name: str) -> ModelCapability:
        return ModelCapability(
            provider=name,
            model=self.model,
            family=self.family,
            protocol=PROTOCOLS[self.family],
            local=self.local,
            context_tokens=self.context_tokens,
            streaming=self.streaming,
            tools=self.tools,
            structured=self.structured,
            price_version=self.price.version if self.price else None,
            input_nanos=self.price.input_nanos if self.price else None,
            output_nanos=self.price.output_nanos if self.price else None,
            tier=self.effective_tier,
            quality_tier=self.quality_tier,
            is_free=self.is_free,
            rpm_limit=self.rpm_limit,
            tpm_limit=self.tpm_limit,
        )

    @property
    def local(self) -> bool:
        return urlsplit(self.url).hostname == "127.0.0.1"

    @property
    def url(self) -> str:
        return self.endpoint or DEFAULTS[self.family]

    @model_validator(mode="after")
    def validate_endpoint(self) -> Self:
        if self.family == "compatible" and not self.endpoint:
            raise ValueError("Configure the exact chat completions URL")
        if self.endpoint and self.family not in ("compatible", "ollama", "llama_cpp"):
            raise ValueError("Use a compatible provider for a custom endpoint")
        if self.family == "gemini" and not re.fullmatch(r"[a-zA-Z0-9_.-]+", self.model):
            raise ValueError("Invalid model name")
        if not re.fullmatch(r"https?://[a-z0-9.-]+(?::[0-9]{1,5})?/[A-Za-z0-9_./-]+", self.url):
            raise ValueError("Use a canonical endpoint without credentials, query or fragment")
        parsed = urlsplit(self.url)
        host = parsed.hostname or ""
        if parsed.port == 0 or ".." in parsed.path or not host:
            raise ValueError("Invalid endpoint")
        if self.local:
            if parsed.scheme != "http" or not parsed.port or self.secret_env:
                raise ValueError("Use an explicitly ported, unauthenticated loopback endpoint")
        elif (
            parsed.scheme != "https"
            or not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,63}", host)
            or self.family in ("ollama", "llama_cpp")
        ):
            raise ValueError("Use local Ollama/llama.cpp or HTTPS with a public DNS name")
        if not self.local and not self.secret_env:
            raise ValueError("External providers require a named credential")
        if self.tier == "local" and not self.local:
            raise ValueError("Local tier requires a loopback endpoint")
        if (
            self.tier == "free"
            and self.price is not None
            and (self.price.input_nanos > 0 or self.price.output_nanos > 0)
        ):
            raise ValueError("Free-tier providers must declare zero pricing")
        return self


def public_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not (
            isinstance(address, ipaddress.IPv6Address)
            and (
                address.is_site_local
                or address.ipv4_mapped
                or address.sixtofour
                or address.teredo
                or address in ipaddress.ip_network("64:ff9b::/96")
            )
        )
    )


class Route(StrictInput):
    candidates: Annotated[tuple[ResourceId, ...], Field(min_length=1, max_length=8)]
    classification: DataClass = "local"
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 30
    default_mode: RoutingMode = "configured"


class GatewayConfig(StrictInput):
    providers: Annotated[dict[ResourceId, Provider], Field(min_length=1, max_length=32)]
    routes: Annotated[dict[ResourceId, Route], Field(min_length=1, max_length=32)]
    max_calls: Annotated[int, Field(ge=1, le=100000)]
    max_tokens: Annotated[int, Field(ge=1, le=10**10)]
    max_cost_nanos: Annotated[int, Field(ge=0, le=10**15)] | None = None

    def catalog(self) -> list[ModelRoute]:
        return [
            ModelRoute(
                name=name,
                classification=route.classification,
                timeout_seconds=route.timeout_seconds,
                candidates=tuple(
                    self.providers[alias].capability(alias) for alias in route.candidates
                ),
                default_mode=route.default_mode,
            )
            for name, route in sorted(self.routes.items())
        ]

    @model_validator(mode="after")
    def validate_routes(self) -> Self:
        audiences: dict[str, str] = {}
        for provider in self.providers.values():
            if provider.secret_env:
                prior = audiences.setdefault(provider.secret_env, provider.url)
                if prior != provider.url:
                    raise ValueError("Use one credential reference per endpoint")
        for route in self.routes.values():
            for name in route.candidates:
                if name not in self.providers:
                    raise ValueError("Unknown route destination")
                if route.classification == "local" and not self.providers[name].local:
                    raise ValueError("Local routes require local destinations")
        return self


def load_config(profile: LocalProfile) -> GatewayConfig:
    path = profile.directory / "gateway.json"
    try:
        _check_owned(path)
        with path.open("rb") as file:
            data = file.read(65537)
        if len(data) > 65536:
            raise LocalProfileError("gateway.json exceeds the 64 KiB configuration limit.")
        return GatewayConfig.model_validate_json(data)
    except FileNotFoundError:
        raise LocalProfileError(
            "Missing gateway.json in the local profile. Start with "
            "examples/free-gateway/gateway.example.json and set owner-only permissions."
        ) from None
    except ValidationError as exc:
        # Error messages, dynamic field names and input values can all contain credentials.
        first = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        loc = first["loc"]
        field = loc[0] if loc and loc[0] in GatewayConfig.model_fields else "configuration"
        if len(loc) > 2 and loc[2] in (*Provider.model_fields, *Route.model_fields):
            field = f"{field}.*.{loc[2]}"
        if first["type"] == "json_invalid":
            hint = "Check JSON syntax."
        elif first["type"] == "missing":
            hint = f"Required field missing in {field}."
        elif field == "providers" or field.endswith(".endpoint"):
            hint = "Check provider URLs, pricing and credential references."
        elif field == "configuration":
            hint = "Check route destinations, classifications and credential reuse."
        else:
            hint = f"Check {field} against docs/model-gateway.md."
        raise LocalProfileError(f"Invalid gateway.json. {hint}") from None
    except OSError:
        raise LocalProfileError("Cannot read gateway.json. Check file permissions.") from None


def provider_presets() -> list[ProviderPreset]:
    """Return curated local, free-tier, and budget provider configuration templates.

    These are static operator configuration templates with zero embedded credentials.
    Verify provider terms, quotas, privacy, and live pricing before enabling public routes.
    """
    return [
        ProviderPreset(
            id="ollama-local",
            name="Ollama (Local Loopback)",
            family="ollama",
            tier="local",
            quality_tier="standard",
            local=True,
            default_endpoint="http://127.0.0.1:11434/api/chat",
            example_model="qwen2.5:7b-instruct",
            requires_secret_env=False,
            notes=(
                "Zero API cost, fully private on 127.0.0.1:11434. Supports local capability "
                "discovery via /api/tags and works in local_only and free_only modes."
            ),
            example_config={
                "family": "ollama",
                "model": "qwen2.5:7b-instruct",
                "context_tokens": 8192,
                "tier": "local",
                "quality_tier": "standard",
                "tools": True,
                "structured": True,
                "price": {"version": "local-zero", "input_nanos": 0, "output_nanos": 0},
            },
        ),
        ProviderPreset(
            id="llama-cpp-local",
            name="llama.cpp Server (Local GGUF)",
            family="llama_cpp",
            tier="local",
            quality_tier="standard",
            local=True,
            default_endpoint="http://127.0.0.1:8080/v1/chat/completions",
            example_model="local-gguf",
            requires_secret_env=False,
            notes=(
                "Native local llama-server on 127.0.0.1:8080 with OpenAI-compatible chat, "
                "/health readiness, and /v1/models discovery. Eligible for local_only/free_only."
            ),
            example_config={
                "family": "llama_cpp",
                "model": "local-gguf",
                "endpoint": "http://127.0.0.1:8080/v1/chat/completions",
                "context_tokens": 8192,
                "tier": "local",
                "quality_tier": "standard",
                "tools": True,
                "structured": True,
                "price": {"version": "local-zero", "input_nanos": 0, "output_nanos": 0},
            },
        ),
        ProviderPreset(
            id="local-openai-compat",
            name="Local OpenAI-Compatible (LM Studio / vLLM)",
            family="compatible",
            tier="local",
            quality_tier="standard",
            local=True,
            default_endpoint="http://127.0.0.1:1234/v1/chat/completions",
            example_model="local-model",
            requires_secret_env=False,
            notes=(
                "Any loopback OpenAI Chat Completions server (LM Studio, vLLM, Jan, LocalAI). "
                "Discover loaded models via /v1/models without external egress."
            ),
            example_config={
                "family": "compatible",
                "model": "local-model",
                "endpoint": "http://127.0.0.1:1234/v1/chat/completions",
                "context_tokens": 8192,
                "tier": "local",
                "quality_tier": "standard",
                "tools": True,
                "structured": True,
                "price": {"version": "local-zero", "input_nanos": 0, "output_nanos": 0},
            },
        ),
        ProviderPreset(
            id="openrouter-free",
            name="OpenRouter Free Tier (:free models)",
            family="compatible",
            tier="free",
            quality_tier="standard",
            local=False,
            default_endpoint="https://openrouter.ai/api/v1/chat/completions",
            example_model="meta-llama/llama-3.3-70b-instruct:free",
            requires_secret_env=True,
            recommended_secret_env="AGENTOS_KEY_OPENROUTER",
            notes=(
                "Public HTTPS route using explicit :free models. Subject to provider RPM/RPD "
                "quotas and data policy; set classification='public' and rpm_limit=20."
            ),
            example_config={
                "family": "compatible",
                "model": "meta-llama/llama-3.3-70b-instruct:free",
                "endpoint": "https://openrouter.ai/api/v1/chat/completions",
                "secret_env": "AGENTOS_KEY_OPENROUTER",
                "context_tokens": 32768,
                "tier": "free",
                "quality_tier": "standard",
                "rpm_limit": 20,
                "tools": True,
                "structured": True,
                "price": {"version": "openrouter-free", "input_nanos": 0, "output_nanos": 0},
            },
        ),
        ProviderPreset(
            id="groq-free",
            name="Groq Cloud Free Tier",
            family="compatible",
            tier="free",
            quality_tier="standard",
            local=False,
            default_endpoint="https://api.groq.com/openai/v1/chat/completions",
            example_model="llama-3.3-70b-versatile",
            requires_secret_env=True,
            recommended_secret_env="AGENTOS_KEY_GROQ",
            notes=(
                "Fast OpenAI-compatible inference with free developer tier limits (RPM/TPM/RPD). "
                "Requires public classification and operator-verified quota settings."
            ),
            example_config={
                "family": "compatible",
                "model": "llama-3.3-70b-versatile",
                "endpoint": "https://api.groq.com/openai/v1/chat/completions",
                "secret_env": "AGENTOS_KEY_GROQ",
                "context_tokens": 32768,
                "tier": "free",
                "quality_tier": "standard",
                "rpm_limit": 30,
                "tools": True,
                "structured": True,
                "price": {"version": "groq-free", "input_nanos": 0, "output_nanos": 0},
            },
        ),
        ProviderPreset(
            id="gemini-free",
            name="Google Gemini API (Free Tier)",
            family="gemini",
            tier="free",
            quality_tier="high",
            local=False,
            default_endpoint="https://generativelanguage.googleapis.com/v1beta/models",
            example_model="gemini-2.5-flash",
            requires_secret_env=True,
            recommended_secret_env="AGENTOS_KEY_GEMINI",
            notes=(
                "Native Gemini GenerateContent v1beta. Review Google AI Studio free-tier terms "
                "and data retention before sending non-public content."
            ),
            example_config={
                "family": "gemini",
                "model": "gemini-2.5-flash",
                "secret_env": "AGENTOS_KEY_GEMINI",
                "context_tokens": 65536,
                "tier": "free",
                "quality_tier": "high",
                "rpm_limit": 15,
                "tools": True,
                "structured": True,
                "price": {"version": "gemini-free", "input_nanos": 0, "output_nanos": 0},
            },
        ),
        ProviderPreset(
            id="openai-budget",
            name="OpenAI Responses API (Budget-Controlled)",
            family="openai",
            tier="budget",
            quality_tier="high",
            local=False,
            default_endpoint="https://api.openai.com/v1/responses",
            example_model="gpt-4.1-mini",
            requires_secret_env=True,
            recommended_secret_env="AGENTOS_KEY_OPENAI",
            notes=(
                "Paid public API with store=false. Enter verified per-token nanodollar pricing "
                "and a strict max_cost_nanos cap; rejected in free_only and local_only modes."
            ),
            example_config={
                "family": "openai",
                "model": "gpt-4.1-mini",
                "secret_env": "AGENTOS_KEY_OPENAI",
                "context_tokens": 32768,
                "tier": "budget",
                "quality_tier": "high",
                "tools": True,
                "structured": True,
                "price": {"version": "operator-verified", "input_nanos": 400, "output_nanos": 1600},
            },
        ),
        ProviderPreset(
            id="anthropic-standard",
            name="Anthropic Messages API (Quality-First)",
            family="anthropic",
            tier="premium",
            quality_tier="high",
            local=False,
            default_endpoint="https://api.anthropic.com/v1/messages",
            example_model="claude-sonnet-4-5",
            requires_secret_env=True,
            recommended_secret_env="AGENTOS_KEY_ANTHROPIC",
            notes=(
                "Paid public API. Always set operator-verified nanodollar pricing and workspace "
                "budget caps; never eligible in free_only or local_only routing modes."
            ),
            example_config={
                "family": "anthropic",
                "model": "claude-sonnet-4-5",
                "secret_env": "AGENTOS_KEY_ANTHROPIC",
                "context_tokens": 32768,
                "tier": "premium",
                "quality_tier": "high",
                "tools": True,
                "structured": True,
                "price": {
                    "version": "operator-verified",
                    "input_nanos": 3000,
                    "output_nanos": 15000,
                },
            },
        ),
    ]
