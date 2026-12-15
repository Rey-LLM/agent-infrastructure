"""The only outbound HTTP transport for model calls."""

import json
import math
import os
import socket
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

import aiohttp
from aiohttp.abc import ResolveResult
from aiohttp.resolver import ThreadedResolver

from agentos_server.providers.config import Provider, ProviderError, public_address

MAX_BYTES = 2 * 1024 * 1024
MAX_FRAME = 256 * 1024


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
        total=seconds, connect=min(seconds, 5), sock_read=min(seconds, 30)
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
