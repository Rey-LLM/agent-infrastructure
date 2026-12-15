"""Trusted operator configuration and data boundaries."""

import ipaddress
import re
from typing import Annotated, Self
from urllib.parse import urlsplit

from agentos.models import DataClass, Family, ModelCapability, ModelRoute, StrictInput
from agentos.workflows import ResourceId
from pydantic import Field, model_validator

from agentos_server.profile import LocalProfile, LocalProfileError, _check_owned

DEFAULTS = {
    "openai": "https://api.openai.com/v1/responses",
    "anthropic": "https://api.anthropic.com/v1/messages",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models",
    "ollama": "http://127.0.0.1:11434/api/chat",
}
PROTOCOLS = {
    "openai": "v1/responses",
    "anthropic": "v1/messages (2023-06-01)",
    "gemini": "v1beta/generateContent",
    "ollama": "api/chat",
    "compatible": "chat/completions",
}
Rate = Annotated[int, Field(ge=0, le=1_000_000_000)]


class ProviderError(Exception):
    def __init__(self, code: str, *, retryable: bool = False, rejected: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.rejected = rejected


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
        if self.endpoint and self.family not in ("compatible", "ollama"):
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
            or self.family == "ollama"
        ):
            raise ValueError("Use local Ollama or HTTPS with a public DNS name")
        if not self.local and not self.secret_env:
            raise ValueError("External providers require a named credential")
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
                address.ipv4_mapped
                or address.sixtofour
                or address.teredo
                or address in ipaddress.ip_network("64:ff9b::/96")
            )
        )
    )


class Route(StrictInput):
    candidates: Annotated[tuple[ResourceId, ...], Field(min_length=1, max_length=4)]
    classification: DataClass = "local"
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] = 30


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
            raise ValueError("Oversized gateway configuration")
        return GatewayConfig.model_validate_json(data)
    except (ValueError, OSError):
        raise LocalProfileError(
            "Check the private gateway.json file and provider settings."
        ) from None
