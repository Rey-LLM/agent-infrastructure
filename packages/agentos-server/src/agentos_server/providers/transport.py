"""The only outbound HTTP transport and loopback capability discovery for model calls."""

import json
import math
import os
import socket
import time
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from agentos.models import ProviderDiscoveryResult
from aiohttp.abc import ResolveResult
from aiohttp.resolver import ThreadedResolver

from agentos_server.providers.config import Provider, ProviderError, public_address

MAX_BYTES = 2 * 1024 * 1024
MAX_FRAME = 256 * 1024
DISCOVERY_MAX_BYTES = 256 * 1024


class PublicResolver(ThreadedResolver):
    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        records = await super().resolve(host, port, family)
        if not records or not all(public_address(r["host"]) for r in records):
            raise ProviderError("egress_denied", rejected=True)
        return records


def credentials(provider: Provider) -> dict[str, str]:
    headers = {"Accept-Encoding": "identity"}
    if not provider.secret_env:
        return headers
    token = os.environ.get(provider.secret_env)
    if (
        not token
        or not token.isascii()
        or not token.isprintable()
        or any(ch.isspace() for ch in token)
    ):
        raise ProviderError("missing_credential", rejected=True)
    if provider.family == "anthropic":
        headers.update({"x-api-key": token, "anthropic-version": "2023-06-01"})
    elif provider.family == "gemini":
        headers["x-goog-api-key"] = token
    else:
        headers["Authorization"] = "Bearer " + token
    return headers


def decode(raw: bytes | str) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate")
        return result

    try:

        def finite(value: str) -> float:
            number = float(value)
            if not math.isfinite(number):
                raise ValueError("Non-finite JSON number")
            return number

        data = json.loads(raw, object_pairs_hook=unique, parse_float=finite, parse_constant=finite)
        if not isinstance(data, dict):
            raise ValueError("object required")
        json.dumps(data, ensure_ascii=False).encode("utf8")
        return data
    except (ValueError, RecursionError):
        raise ProviderError("malformed_response") from None


def _parse_retry_after(header_value: str | None) -> int | None:
    if not header_value:
        return None
    raw = header_value.strip()
    if raw.isascii() and raw.isdigit():
        digits = raw.lstrip("0")
        if not digits:
            return None
        return 300 if len(digits) > 3 else min(int(digits), 300)
    try:
        when = parsedate_to_datetime(raw)
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        delta = math.ceil((when - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, IndexError, OverflowError):
        return None
    return min(delta, 300) if delta > 0 else None


async def frames(
    content: aiohttp.StreamReader, stream: bool, ndjson: bool
) -> AsyncIterator[dict[str, Any]]:
    size = 0
    pending = bytearray()
    frame = bytearray()
    async for chunk in content.iter_chunked(16384):
        size += len(chunk)
        if size > MAX_BYTES:
            raise ProviderError("response_limit")
        pending.extend(chunk)
        if not stream:
            continue
        while b"\n" in pending:
            raw, _, pending = pending.partition(b"\n")
            line = raw.rstrip(b"\r")
            if ndjson:
                if line.strip():
                    yield decode(bytes(line))
            elif line.startswith(b"data:"):
                frame.extend(line[5:].lstrip() + b"\n")
                if len(frame) > MAX_FRAME:
                    raise ProviderError("frame_limit")
            elif not line and frame:
                if frame.strip() == b"[DONE]":
                    return
                payload = decode(bytes(frame))
                frame.clear()
                yield payload
        if len(pending) > MAX_FRAME:
            raise ProviderError("frame_limit")
    if not stream or (ndjson and pending.strip()):
        yield decode(bytes(pending))
    elif pending.strip() or frame:
        raise ProviderError("truncated_stream")


async def dispatch(
    provider: Provider, body: dict[str, Any], stream: bool, seconds: float
) -> AsyncGenerator[dict[str, Any], None]:
    url = provider.url
    if provider.family == "gemini":
        method = "streamGenerateContent?alt=sse" if stream else "generateContent"
        url += f"/{provider.model}:{method}"
    headers = credentials(provider)
    timeout = aiohttp.ClientTimeout(
        total=seconds,
        connect=min(seconds, 5),
        sock_read=seconds if provider.local else min(seconds, 30),
    )
    connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False, limit=1)
    try:
        async with aiohttp.ClientSession(
            connector=connector,
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=timeout,
            auto_decompress=False,
        ) as client:
            async with client.post(
                url, json=body, headers=headers, allow_redirects=False
            ) as response:
                status = response.status
                if status in (401, 403):
                    raise ProviderError("provider_auth", rejected=True)
                if status in (429, 503):
                    raise ProviderError(
                        "rate_limited" if status == 429 else "unavailable",
                        retryable=True,
                        rejected=True,
                        retry_after_seconds=_parse_retry_after(response.headers.get("Retry-After")),
                    )
                if status != 200:
                    raise ProviderError(
                        "redirect_denied" if 300 <= status < 400 else "provider_http",
                        rejected=status < 500,
                    )
                async for frame in frames(response.content, stream, provider.family == "ollama"):
                    yield frame
    except aiohttp.ClientSSLError:
        raise ProviderError("tls_failure", rejected=True) from None
    except aiohttp.ClientConnectorError:
        raise ProviderError("connect_failure", retryable=True, rejected=True) from None
    except TimeoutError:
        raise ProviderError("provider_timeout") from None
    except aiohttp.ClientError:
        raise ProviderError("interrupted_response") from None


async def _read_bounded_json(response: aiohttp.ClientResponse) -> dict[str, Any]:
    raw = bytearray()
    async for chunk in response.content.iter_chunked(16384):
        raw.extend(chunk)
        if len(raw) > DISCOVERY_MAX_BYTES:
            raise ProviderError("response_limit")
    return decode(bytes(raw))


async def discover_local_provider(
    name: str, provider: Provider, *, timeout_seconds: float = 2.0
) -> ProviderDiscoveryResult:
    """Safely discover loaded models on a configured loopback provider without external egress."""
    if not provider.local:
        return ProviderDiscoveryResult(
            provider=name,
            family=provider.family,
            local=False,
            reachable=False,
            status="skipped_remote",
            configured_model=provider.model,
            configured_model_available=None,
            discovered_models=(),
            latency_ms=None,
        )
    parsed = urlsplit(provider.url)
    origin = f"http://127.0.0.1:{parsed.port}"
    probe_path = "/api/tags" if provider.family == "ollama" else "/v1/models"
    if provider.family != "ollama" and parsed.path.endswith("/chat/completions"):
        probe_path = parsed.path.removesuffix("/chat/completions") + "/models"
    timeout = aiohttp.ClientTimeout(total=timeout_seconds, connect=min(timeout_seconds, 1.0))
    start = time.monotonic()
    try:
        async with aiohttp.ClientSession(
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=timeout,
            auto_decompress=False,
        ) as client:
            if provider.family == "llama_cpp":
                async with client.get(f"{origin}/health", allow_redirects=False) as health_resp:
                    if health_resp.status >= 500:
                        return ProviderDiscoveryResult(
                            provider=name,
                            family=provider.family,
                            local=True,
                            reachable=False,
                            status="http_error",
                            configured_model=provider.model,
                            configured_model_available=False,
                            discovered_models=(),
                            latency_ms=int((time.monotonic() - start) * 1000),
                        )
            async with client.get(
                f"{origin}{probe_path}",
                headers={"Accept-Encoding": "identity"},
                allow_redirects=False,
            ) as resp:
                elapsed = int((time.monotonic() - start) * 1000)
                if resp.status != 200:
                    return ProviderDiscoveryResult(
                        provider=name,
                        family=provider.family,
                        local=True,
                        reachable=False,
                        status="http_error",
                        configured_model=provider.model,
                        configured_model_available=None,
                        discovered_models=(),
                        latency_ms=elapsed,
                    )
                payload = await _read_bounded_json(resp)
    except ProviderError:
        return ProviderDiscoveryResult(
            provider=name,
            family=provider.family,
            local=True,
            reachable=True,
            status="malformed",
            configured_model=provider.model,
            configured_model_available=None,
            discovered_models=(),
            latency_ms=int((time.monotonic() - start) * 1000),
        )
    except (aiohttp.ClientError, TimeoutError, OSError):
        return ProviderDiscoveryResult(
            provider=name,
            family=provider.family,
            local=True,
            reachable=False,
            status="unreachable",
            configured_model=provider.model,
            configured_model_available=None,
            discovered_models=(),
            latency_ms=int((time.monotonic() - start) * 1000),
        )

    ollama = provider.family == "ollama"
    entries = payload.get("models" if ollama else "data")
    models: dict[str, None] = {}
    available = False
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            value = (entry.get("name") or entry.get("model")) if ollama else entry.get("id")
            if not isinstance(value, str) or not value.isprintable() or not value.strip():
                continue
            # Search the whole byte-bounded response. Never match a truncated identifier.
            if value == provider.model or (
                ollama
                and ":" not in provider.model.rsplit("/", 1)[-1]
                and value == provider.model + ":latest"
            ):
                available = True
            if len(models) < 100 and len(value) <= 128:
                models[value] = None
    if not isinstance(entries, list) or (entries and not models and not available):
        return ProviderDiscoveryResult(
            provider=name,
            family=provider.family,
            local=True,
            reachable=True,
            status="malformed",
            configured_model=provider.model,
            configured_model_available=None,
            latency_ms=int((time.monotonic() - start) * 1000),
        )
    discovered = tuple(models)
    return ProviderDiscoveryResult(
        provider=name,
        family=provider.family,
        local=True,
        reachable=True,
        status="ok",
        configured_model=provider.model,
        configured_model_available=available,
        discovered_models=discovered,
        latency_ms=int((time.monotonic() - start) * 1000),
    )
