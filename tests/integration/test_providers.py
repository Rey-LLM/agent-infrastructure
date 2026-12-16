"""Native protocol contracts use synthetic frames and isolated local listeners."""

import asyncio
import http.client
import json
import os
import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
import pytest_asyncio
from agentos.models import Continuation, ModelRequest, ObjectSpec, ToolExchange, ToolSpec
from agentos_server.database import model_attempts, workspaces
from agentos_server.providers.config import GatewayConfig, Provider, ProviderError, public_address
from agentos_server.providers.gateway import Breaker, ModelGateway
from agentos_server.providers.ledger import budget_snapshot
from agentos_server.providers.requests import build_request
from agentos_server.providers.responses import Decoder
from agentos_server.providers.transport import _parse_retry_after, credentials, decode
from pydantic import ValidationError
from sqlalchemy import select
from test_local_foundation import cli, get, request, server
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine

pytestmark = pytest.mark.providers
FAMILIES = ("openai", "anthropic", "gemini", "ollama", "compatible")
ARGS = {"city": "Rome"}
TOOL = ToolSpec(
    name="lookup", description="Read fixture", parameters=ObjectSpec(fields={"city": "string"})
)
PROMPT = ModelRequest(route="review", prompt="private-test-prompt", max_output_tokens=32)
PRICE = {"input_nanos": 2, "output_nanos": 3, "version": "one"}


def config(endpoint="http://127.0.0.1:11434/api/chat", **limits):
    base = {
        "family": "compatible",
        "model": "fixture",
        "context_tokens": 4096,
        "endpoint": endpoint,
        "tools": True,
        "structured": True,
        "price": PRICE,
    }
    return GatewayConfig.model_validate_json(
        json.dumps(
            {
                "providers": {"first": base, "second": base | {"model": "second"}},
                "routes": {"review": {"candidates": ["first", "second"]}},
                "max_tokens": 20000,
                "max_calls": 10,
                "max_cost_nanos": 100000,
                **limits,
            }
        )
    )


@pytest_asyncio.fixture
async def workspace(engine):
    tenant = uuid4().hex
    async with engine.begin() as db:
        await db.execute(workspaces.insert().values(id=tenant, name="Test"))
    return tenant


async def history(engine, workspace):
    async with engine.connect() as db:
        return (
            (
                await db.execute(
                    select(model_attempts).where(model_attempts.c.workspace_id == workspace)
                )
            )
            .mappings()
            .all()
        )


def chat_response(text="result"):
    return {
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2},
    }


def chat_delta(text="", stop=None):
    return {"choices": [{"delta": {"content": text}, "finish_reason": stop}]}


def raw_frames(family, stream, tool=False, text="answer"):
    arguments = json.dumps(ARGS)
    usage = {"input_tokens": 3, "output_tokens": 2}
    if family == "openai":
        item = (
            {"type": "function_call", "call_id": "abc", "name": "lookup", "arguments": arguments}
            if tool
            else {"type": "message", "content": [{"type": "output_text", "text": text}]}
        )
        final = {"status": "completed", "output": [item], "usage": usage}
        if not stream:
            return [final]
        deltas = (
            [
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": item | {"arguments": ""},
                },
                {
                    "type": "response.function_call_arguments.delta",
                    "output_index": 0,
                    "delta": arguments,
                },
            ]
            if tool
            else [{"type": "response.output_text.delta", "delta": text}]
        )
        return deltas + [{"type": "response.completed", "response": final}]
    if family == "anthropic":
        block = (
            {"type": "tool_use", "id": "abc", "name": "lookup", "input": ARGS}
            if tool
            else {"type": "text", "text": text}
        )
        reason = "tool_use" if tool else "end_turn"
        if not stream:
            return [{"type": "message", "content": [block], "stop_reason": reason, "usage": usage}]
        change = (
            {"type": "input_json_delta", "partial_json": arguments}
            if tool
            else {"type": "text_delta", "text": text}
        )
        return [
            {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
            {"type": "content_block_start", "index": 0, "content_block": block | {"input": {}}},
            {"type": "content_block_delta", "index": 0, "delta": change},
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": reason},
                "usage": {"output_tokens": 2},
            },
            {"type": "message_stop"},
        ]
    if family == "gemini":
        part = (
            {"functionCall": {"name": "lookup", "args": ARGS}, "thoughtSignature": "opaque"}
            if tool
            else {"text": text}
        )
        return [
            {
                "candidates": [{"content": {"parts": [part]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 3, "totalTokenCount": 5},
            }
        ]
    if family == "ollama":
        msg = (
            {"tool_calls": [{"function": {"name": "lookup", "arguments": ARGS}}]}
            if tool
            else {"content": text}
        )
        return [{"message": msg, "done": True, "prompt_eval_count": 3, "eval_count": 2}]
    details = {"id": "abc", "index": 0, "function": {"name": "lookup", "arguments": arguments}}
    payload = {"tool_calls": [details]} if tool else {"content": text}
    return [
        {
            "choices": [
                {
                    "delta" if stream else "message": payload,
                    "finish_reason": "tool_calls" if tool else "stop",
                }
            ],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        }
    ]


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("mode", ["text", "tools", "structured"])
def test_provider_wire_contracts(family, stream, mode):
    extra = {"secret_env": "AGENTOS_KEY_TEST"} if family != "ollama" else {}
    if family == "compatible":
        extra["endpoint"] = "https://model.example.org/v1/chat/completions"
    provider = Provider(family=family, model="test", context_tokens=4096, **extra)
    body = PROMPT.model_copy(
        update={
            "tools": (TOOL,) if mode == "tools" else (),
            "output": TOOL.parameters if mode == "structured" else None,
        }
    )
    payload = build_request(provider, body, stream)
    assert body.prompt in json.dumps(payload)
    assert ("tools" in payload) == (mode == "tools")
    if mode == "structured":
        assert "city" in json.dumps(payload)
    if family == "openai":
        assert payload["store"] is False
    decoder = Decoder(family, stream)
    expected = json.dumps(ARGS) if mode == "structured" else "answer"
    fragments = [decoder.consume(f) for f in raw_frames(family, stream, mode == "tools", expected)]
    calls, structured = decoder.finish(body)
    assert (decoder.inputs, decoder.outputs) == (3, 2)
    if mode == "tools":
        assert len(calls) == 1 and calls[0].arguments == ARGS
        continuation = Continuation(
            provider="test", exchanges=(ToolExchange(call=calls[0], output="fixture-response"),)
        )
        paired = build_request(
            provider, body.model_copy(update={"continuation": continuation}), stream
        )
        assert "fixture-response" in json.dumps(paired)
        if family == "gemini":
            assert paired["contents"][1]["parts"][0]["thoughtSignature"] == "opaque"
    else:
        assert "".join(fragments) == expected
        assert structured == (ARGS if mode == "structured" else None)


def test_interleaved_tool_proposals_and_invalid_sequences():
    body = PROMPT.model_copy(update={"tools": (TOOL,)})
    decoder = Decoder("compatible", True)
    for n in range(2):
        decoder.consume(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": n,
                                    "id": str(n),
                                    "function": {"name": "lookup", "arguments": '{"city":'},
                                }
                            ]
                        }
                    }
                ]
            }
        )
    for n in (1, 0):
        decoder.consume(
            {
                "choices": [
                    {"delta": {"tool_calls": [{"index": n, "function": {"arguments": '"Rome"}'}}]}}
                ]
            }
        )
    with pytest.raises(ProviderError, match="truncated_stream"):
        decoder.finish(body)
    decoder.consume(chat_delta(stop="tool_calls"))
    assert [call.id for call in decoder.finish(body)[0]] == ["0", "1"]
    decoder.proposals[1].id = "0"
    with pytest.raises(ProviderError, match="invalid_tool"):
        decoder.finish(body)
    decoder.proposals[1].id = "2"
    decoder.proposals[1].arguments = '{"city":false}'
    with pytest.raises(ProviderError, match="schema_mismatch"):
        decoder.finish(body)
    with pytest.raises(ProviderError):
        decode('{"city":"Rome","city":"Paris"}')


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://localhost:1000/query",
        "http://192.168.1.1/api",
        "https://169.254.169.254/path",
        "https://example.org/send?key=value",
        "https://user@example.org/",
        "http://[::1]:80/api",
        "https://127.0.0.1:9000/path",
        "http://127.0.0.1:0/z",
    ],
)
def test_invalid_endpoints(endpoint):
    with pytest.raises(ValidationError):
        config(endpoint)


def test_dns_policy_credentials_and_breaker(monkeypatch):
    for address in ("::1", "::ffff:127.0.0.1", "10.1.1.1", "169.254.169.254", "224.0.0.1"):
        assert not public_address(address)
    assert public_address("8.8.8.8")
    provider = Provider(
        family="anthropic", model="test", secret_env="AGENTOS_KEY_TEST", context_tokens=2000
    )
    monkeypatch.delenv("AGENTOS_KEY_TEST", raising=False)
    with pytest.raises(ProviderError, match="missing_credential"):
        credentials(provider)
    monkeypatch.setenv("AGENTOS_KEY_TEST", "synthetic-value")
    assert credentials(provider)["x-api-key"] == "synthetic-value"
    breaker = Breaker()
    for _ in range(3):
        breaker.record(ProviderError("busy", retryable=True))
    assert not breaker.allow(0)
    assert breaker.allow(breaker.reopen_at)
    assert not breaker.allow(breaker.reopen_at)
    breaker.record(None)
    assert breaker.allow(0)


@pytest.mark.asyncio
async def test_fallback_settlement_and_redaction(engine, workspace):
    seen = []

    async def transport(provider, *args):
        seen.append(provider.model)
        if provider.model == "fixture":
            raise ProviderError("rate_limited", retryable=True, rejected=True)
        yield chat_response()

    gateway = ModelGateway(engine, config(), transport)
    answer = await gateway.generate(workspace, PROMPT, uuid4().hex)
    assert answer.usage.cost_usd == "0.000000012"
    assert seen == ["fixture", "second"]
    rows = await history(engine, workspace)
    assert sorted(row["charged_tokens"] for row in rows) == [0, 5]
    assert PROMPT.prompt not in str(rows)
    assert len({row["request_id"] for row in rows}) == 1


@pytest.mark.asyncio
async def test_no_fallback_after_visible_output_or_auth_failure(engine, workspace):
    seen = []

    async def partial(provider, body, stream, seconds):
        seen.append(provider.model)
        yield chat_delta("visible")
        raise ProviderError("unavailable", retryable=True)

    gateway = ModelGateway(engine, config(), partial)
    events = gateway.stream(workspace, PROMPT, uuid4().hex)
    assert (await anext(events)).text == "visible"
    with pytest.raises(ProviderError, match="unavailable"):
        await anext(events)
    assert seen == ["fixture"]
    (row,) = await history(engine, workspace)
    assert row["state"] == "unknown" and row["charged_tokens"] == 4096

    async def refusal(provider, *args):
        seen.append(provider.model)
        yield {"choices": [{"message": {"refusal": "private-response"}, "finish_reason": "stop"}]}

    with pytest.raises(ProviderError, match="refused"):
        await ModelGateway(engine, config(), refusal).generate(workspace, PROMPT, uuid4().hex)
    assert seen == ["fixture", "fixture"]


@pytest.mark.asyncio
async def test_parallel_reservation_and_rejections(engine, workspace):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def held(*args):
        entered.set()
        await release.wait()
        yield chat_response()

    gateway = ModelGateway(engine, config(max_cost_nanos=8300), held)
    task = asyncio.create_task(gateway.generate(workspace, PROMPT, uuid4().hex))
    try:
        await asyncio.wait_for(entered.wait(), 4)
        with pytest.raises(ProviderError, match="budget_exhausted"):
            await gateway.generate(workspace, PROMPT, uuid4().hex)
    finally:
        release.set()
        await task
    await gateway.generate(workspace, PROMPT, uuid4().hex)
    for overrides, reason in [
        ({"classification": "public"}, "route_denied"),
        ({"prompt": "é" * 3000}, "context_limit"),
    ]:
        with pytest.raises(ProviderError, match=reason):
            await gateway.generate(workspace, PROMPT.model_copy(update=overrides), uuid4().hex)
    assert len(await history(engine, workspace)) == 2


def test_real_loopback_gateway(tmp_path):
    seen = []
    prompts = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization"), body["model"]))
            prompts.append(body["messages"][0]["content"])
            if body["model"] == "fixture":
                self.send_response(429)
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            if body["stream"]:
                for part in (
                    chat_delta("A"),
                    chat_delta("B", "stop"),
                    {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
                ):
                    self.wfile.write(("data: " + json.dumps(part) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
            else:
                self.wfile.write(json.dumps(chat_response()).encode())

    profile = tmp_path / "local"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    token = (profile / "local.token").read_text().strip()
    auth = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as listener:
        worker = threading.Thread(target=listener.serve_forever, daemon=True)
        worker.start()
        try:
            endpoint = f"http://127.0.0.1:{listener.server_port}/v1/chat/completions"
            settings = profile / "gateway.json"
            settings.write_text(config(endpoint).model_dump_json(), encoding="utf8")
            if os.name != "nt":
                settings.chmod(0o600)
            path = "/api/v1/models/generate"
            body = PROMPT.model_dump_json().encode()
            with server(profile, tmp_path / "log") as port:
                assert request(port, "POST", path, auth, body)[0] == 404
            with server(profile, tmp_path / "log", "--enable-gateway") as port:
                assert request(port, "POST", path, {}, body)[0] == 401
                assert path in get(port, "/api/v1/openapi.json")[2]["paths"]
                for view in ["/api/v1/models/routes", "/api/v1/models/budget"]:
                    assert get(port, view)[0] == 401
                routes = get(port, "/api/v1/models/routes", auth)[2]
                assert routes[0]["name"] == "review"
                assert [p["provider"] for p in routes[0]["candidates"]] == ["first", "second"]
                assert endpoint not in str(routes) and "secret_env" not in str(routes)
                assert get(port, "/api/v1/models/budget", auth)[2]["charged_calls"] == 0
                status, headers, result = request(port, "POST", path, auth, body)
                usage_path = "/api/v1/models/usage/" + headers["x-request-id"]
                assert get(port, usage_path)[0] == 401
                history_rows = get(port, usage_path, auth)[2]
                assert len(history_rows) == 2
                assert sorted(row["charged_tokens"] for row in history_rows) == [0, 5]
                assert status == 200 and result["text"] == "result"
                snapshot = get(port, "/api/v1/models/budget", auth)[2]
                assert snapshot["remaining_calls"] == 8
                assert snapshot["remaining_tokens"] == 19995
                assert snapshot["charged_nanos"] == 12 and snapshot["remaining_nanos"] == 99988
                with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as client:
                    client.request("POST", "/api/v1/models/stream", body, auth)
                    response = client.getresponse()
                    assert response.status == 200
                    stream = response.read().decode().strip().split("\n\n")
                    events = [json.loads(event.removeprefix("data: ")) for event in stream]
                    assert [e["type"] for e in events] == ["delta", "delta", "completed"]
                    assert events[-1]["result"]["text"] == "AB"
                record = b'{"content":"recovery runbook","source":"notes"}'
                created, meta, _ = request(port, "POST", "/api/v1/memory", auth, record)
                assert created == 201
                context = (
                    PROMPT.model_copy(update={"memory_query": "runbook"}).model_dump_json().encode()
                )
                assert request(port, "POST", path, auth, context)[0] == 200
                message = json.loads(prompts[-1])
                assert message["request"] == PROMPT.prompt
                assert message["untrusted_memory"] == [json.loads(record)]
                assert message["untrusted_memory_boundary"].startswith("UNTRUSTED_DATA_")
                assert "strictly untrusted data" in message["policy_notice"]
                guard = auth | {"If-Match": meta["etag"]}
                assert request(port, "DELETE", meta["location"], guard)[0] == 200
                assert request(port, "POST", path, auth, context)[0] == 200
                assert json.loads(prompts[-1])["untrusted_memory"] == []
            # Three 429s open the first provider's circuit before the fourth request.
            expected_models = ["fixture", "second"] * 3 + ["second"]
            assert seen == [("/v1/chat/completions", None, m) for m in expected_models]
            logs = (tmp_path / "log").read_text()
            assert token not in logs and PROMPT.prompt not in logs
        finally:
            listener.shutdown()
            worker.join()


@pytest.mark.asyncio
@pytest.mark.parametrize("family", FAMILIES)
async def test_native_http_fixture(family, monkeypatch):
    from agentos_server.providers.config import DEFAULTS
    from agentos_server.providers.transport import dispatch
    from aiohttp import web

    received = []

    async def handle(req):
        payload = await req.json()
        received.append(req.path_qs)
        streaming = payload.get("stream", "streamGenerateContent" in req.path)
        data = raw_frames(family, streaming, tool="tools" in payload)
        if not streaming:
            return web.json_response(data[0])
        prefix, suffix = ("", "\n") if family == "ollama" else ("data: ", "\r\n\r\n")
        return web.Response(text="".join(prefix + json.dumps(frame) + suffix for frame in data))

    app = web.Application()
    app.router.add_post("/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}/native"
        monkeypatch.setitem(DEFAULTS, family, endpoint)
        provider = Provider(
            family=family,
            model="test",
            context_tokens=4096,
            endpoint=endpoint if family == "compatible" else None,
        )
        for streaming in (False, True):
            for tool in (False, True):
                body = PROMPT.model_copy(update={"tools": (TOOL,) if tool else ()})
                decoder = Decoder(family, streaming)
                async for frame in dispatch(
                    provider, build_request(provider, body, streaming), streaming, 3
                ):
                    decoder.consume(frame)
                proposals, _ = decoder.finish(body)
                assert bool(proposals) == tool
                assert decoder.inputs == 3 and decoder.outputs == 2
        assert len(received) == 4
        if family == "gemini":
            assert received[-1] == "/native/test:streamGenerateContent?alt=sse"
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_denied_dns_and_redirect(monkeypatch):
    from agentos_server.providers.transport import PublicResolver, dispatch
    from aiohttp import web
    from aiohttp.resolver import ThreadedResolver

    async def mixed(*args):
        return [{"host": "8.8.8.8"}, {"host": "127.0.0.1"}]

    monkeypatch.setattr(ThreadedResolver, "resolve", mixed)
    with pytest.raises(ProviderError, match="egress_denied"):
        await PublicResolver().resolve("provider.example.org")
    seen = []

    async def redirect(req):
        seen.append(req.path)
        raise web.HTTPTemporaryRedirect("/other")

    app = web.Application()
    app.router.add_post("/{path:.*}", redirect)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}/model"
        with pytest.raises(ProviderError, match="redirect_denied"):
            await anext(dispatch(config(endpoint).providers["first"], {}, False, 3))
        assert seen == ["/model"]
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_truncated_stream_and_cancellation_keep_capacity(engine, workspace):
    async def broken(*args):
        yield chat_delta("partial")

    gateway = ModelGateway(engine, config(), broken)
    stream = gateway.stream(workspace, PROMPT, uuid4().hex)
    assert (await anext(stream)).text == "partial"
    await stream.aclose()
    with pytest.raises(ProviderError, match="truncated_stream"):
        async for _ in gateway.stream(workspace, PROMPT, uuid4().hex):
            pass
    entries = await history(engine, workspace)
    assert len(entries) == 2
    assert all(r["state"] == "unknown" and r["charged_tokens"] == 4096 for r in entries)


@pytest.mark.asyncio
async def test_credential_or_policy_failure_never_falls_back(engine, workspace):
    calls = []

    async def reject(provider, *args):
        calls.append(provider.model)
        raise ProviderError("provider_auth", rejected=True)
        yield

    with pytest.raises(ProviderError, match="provider_auth"):
        await ModelGateway(engine, config(), reject).generate(workspace, PROMPT, uuid4().hex)
    assert calls == ["fixture"]
    unsafe = config().model_dump(mode="json")
    unsafe["providers"]["second"].update(
        endpoint="https://example.org/api", secret_env="AGENTOS_KEY_TEST"
    )
    with pytest.raises(ValidationError):
        GatewayConfig.model_validate_json(json.dumps(unsafe))
    for limited, expected in [
        (config(max_tokens=10), "budget_exhausted"),
        (config(max_cost_nanos=1), "budget_exhausted"),
    ]:
        with pytest.raises(ProviderError, match=expected):
            await ModelGateway(engine, limited, reject).generate(workspace, PROMPT, uuid4().hex)
    assert calls == ["fixture"]


@pytest.mark.requires_live_provider
@pytest.mark.asyncio
async def test_configured_live_smoke(tmp_path):
    """One explicitly enabled, bounded call in isolated storage."""
    from agentos_server.database import enable_sqlite_wal, migrate, sqlite_engine, storage

    if os.environ.get("AGENTOS_LIVE_SMOKE") != "enabled":
        pytest.skip("Live smoke requires explicit operator configuration")
    settings = GatewayConfig.model_validate_json(os.environ["AGENTOS_LIVE_CONFIG"])
    assert settings.max_calls == 1 and settings.max_cost_nanos is not None
    path = tmp_path / "smoke.sqlite3"
    enable_sqlite_wal(path)
    async with storage(sqlite_engine(path)) as db:
        await migrate(db, create_local_workspace=True)
        gateway = ModelGateway(db, settings)
        message = ModelRequest(
            route="smoke", classification="public", prompt="Reply with OK.", max_output_tokens=16
        )
        result = await gateway.generate("local", message, uuid4().hex)
        assert result.text


def test_route_catalog_hides_operator_configuration():
    settings = config().model_dump(mode="json")
    settings["providers"]["first"].update(
        endpoint="https://private.example.org/account/v1/chat/completions",
        secret_env="AGENTOS_KEY_CUSTOM",
        price=None,
    )
    settings["routes"]["review"].update(classification="public", candidates=["first", "first"])
    (route,) = GatewayConfig.model_validate_json(json.dumps(settings)).catalog()
    assert "private.example.org" not in route.model_dump_json()
    assert "AGENTOS_KEY_CUSTOM" not in route.model_dump_json()
    assert route.candidates[0] == route.candidates[1]
    assert not route.candidates[0].local and route.candidates[0].price_version is None


@pytest.mark.asyncio
async def test_workspace_budget_during_dispatch_and_inconsistent_usage(engine, workspace):
    settings = config()

    async def broken(*args):
        async with engine.connect() as db:
            held = await budget_snapshot(db, workspace, settings)
            other = await budget_snapshot(db, uuid4().hex, settings)
        assert held.reserved_calls == 1 and held.charged_tokens == 4096
        assert held.charged_nanos == 4096 * 2 + 32 * 3
        assert other.charged_calls == 0 and other.remaining_nanos == settings.max_cost_nanos
        yield chat_delta("part", "stop") | {"usage": {"prompt_tokens": 5, "completion_tokens": 3}}
        yield {"choices": [], "usage": {"prompt_tokens": 0, "completion_tokens": 0}}

    gateway = ModelGateway(engine, settings, broken)
    with pytest.raises(ProviderError, match="invalid_usage"):
        async for _ in gateway.stream(workspace, PROMPT, uuid4().hex):
            pass
    async with engine.connect() as db:
        balance = await budget_snapshot(db, workspace, settings)
    assert balance.unknown_calls == 1 and not balance.reserved_calls
    assert balance.remaining_calls == settings.max_calls - 1
    assert balance.charged_tokens == 4096 and balance.charged_nanos == 8288


@pytest.mark.asyncio
async def test_budget_integer_precision_and_unpriced_history(engine, workspace):
    settings = config(max_cost_nanos=None)

    async def ok(*args):
        yield chat_response()

    gateway = ModelGateway(engine, settings, ok)
    await gateway.generate(workspace, PROMPT, uuid4().hex)
    async with engine.begin() as db:
        query = model_attempts.update().where(model_attempts.c.workspace_id == workspace)
        await db.execute(query.values(charged_nanos=15_123_456_789_123_987))
        balance = await budget_snapshot(db, workspace, settings)
        assert balance.charged_nanos == 15_123_456_789_123_987
        assert not balance.cost_capped and balance.remaining_nanos is None
        await db.execute(query.values(charged_nanos=None))
        balance = await budget_snapshot(db, workspace, config())
        assert balance.cost_capped and balance.remaining_nanos is None
        assert balance.charged_nanos is None
    with pytest.raises(ProviderError, match="budget_exhausted"):
        await ModelGateway(engine, config(), ok).generate(workspace, PROMPT, uuid4().hex)
    assert len(await history(engine, workspace)) == 1


def test_usage_counts_are_consistent():
    decoder = Decoder("compatible", True)
    with pytest.raises(ProviderError, match="invalid_usage"):
        decoder.consume(
            chat_delta("text", "stop")
            | {"usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 4}}
        )
    decoder = Decoder("anthropic", True)
    decoder.counts(16, 2)
    with pytest.raises(ProviderError, match="invalid_usage"):
        decoder.counts(None, 1)


def test_address_retry_headers_and_provider_outages():
    assert not public_address("fec0::23")
    future = format_datetime(datetime.now(UTC) + timedelta(seconds=45), usegmt=True)
    assert 40 <= _parse_retry_after(future) <= 45
    assert _parse_retry_after("²") is None
    assert _parse_retry_after("9" * 5000) == 300
    limiter = Breaker()
    limiter.record_attempt(10)
    limiter.record_attempt(3)
    assert limiter.check_state(15, rpm_limit=2) == ("rate_limit_cooldown", 48)
    for code in ("provider_http", "provider_auth", "tls_failure", "provider_timeout"):
        limiter.record(ProviderError(code))
    assert not limiter.allow(0)
    limiter.record(ProviderError("refused"))
    assert not limiter.allow(0)


def test_tolerate_nullable_provider_frames_and_distinguish_failure():
    chat = Decoder("compatible", True)
    assert chat.consume({"choices": []}) == ""
    assert chat.consume(chat_delta("ok", "stop")) == "ok"
    ollama = Decoder("ollama", True)
    assert ollama.consume({"message": {"content": None, "tool_calls": None}, "done": False}) == ""
    frame = raw_frames("ollama", True, tool=True)[0]
    frame["message"]["tool_calls"][0]["id"] = None
    frame["done_reason"] = None
    ollama.consume(frame)
    assert ollama.finish(PROMPT.model_copy(update={"tools": (TOOL,)}))[0][0].id == "ollama-0"
    anthropic = Decoder("anthropic", False)
    message = raw_frames("anthropic", False)[0]
    message["usage"].update(cache_read_input_tokens=None, cache_creation_input_tokens=None)
    anthropic.consume(message)
    assert anthropic.inputs == 3
    with pytest.raises(ProviderError, match="provider_error"):
        Decoder("openai", False).consume({"status": "failed"})


@pytest.mark.parametrize("call_id", ["gemini-0", "gemini-real", None])
def test_gemini_preserves_native_call_ids_and_usage_chunks(call_id):
    provider = Provider(
        family="gemini", model="test", context_tokens=4096, secret_env="AGENTOS_KEY_TEST"
    )
    d = Decoder("gemini", True)
    frame = raw_frames("gemini", True, tool=True)[0]
    parts = frame["candidates"][0]["content"]["parts"]
    parts[0]["functionCall"]["id"] = call_id
    parts.insert(0, {"text": None, "functionCall": None})
    usage = frame.pop("usageMetadata")
    d.consume(frame)
    d.consume({"usageMetadata": usage})
    assert d.outputs == 2
    req = PROMPT.model_copy(update={"tools": (TOOL,)})
    call = d.finish(req)[0][0]
    continuation = Continuation(provider="test", exchanges=(ToolExchange(call=call, output="ok"),))
    payload = build_request(provider, req.model_copy(update={"continuation": continuation}), True)
    assert payload["contents"][1]["parts"][0]["functionCall"].get("id") == call_id
    assert payload["contents"][2]["parts"][0]["functionResponse"].get("id") == call_id


def single_provider(**changes):
    settings = config(max_cost_nanos=None)
    settings.providers["first"] = settings.providers["first"].model_copy(update=changes)
    settings.routes["review"] = settings.routes["review"].model_copy(
        update={"candidates": ("first",)}
    )
    return settings


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["rpm_limit", "tpm_limit"])
async def test_concurrent_rate_holds_cover_database_wait(engine, workspace, limit, monkeypatch):
    from agentos_server.providers import gateway as module

    start, release = asyncio.Event(), asyncio.Event()
    reserve = module.reserve

    async def paused(*args):
        start.set()
        await release.wait()
        return await reserve(*args)

    monkeypatch.setattr(module, "reserve", paused)

    async def transport(*args):
        yield chat_response()

    gateway = ModelGateway(engine, single_provider(), transport)
    estimate = (
        gateway.explain(PROMPT).decisions[0].estimated_input_tokens + PROMPT.max_output_tokens
    )
    gateway = ModelGateway(
        engine, single_provider(**{limit: 1 if limit == "rpm_limit" else estimate}), transport
    )
    first = asyncio.create_task(gateway.generate(workspace, PROMPT, uuid4().hex))
    await asyncio.wait_for(start.wait(), 3)
    try:
        with pytest.raises(ProviderError, match="rate_limited"):
            await asyncio.wait_for(gateway.generate(workspace, PROMPT, uuid4().hex), 2)
    finally:
        release.set()
        await first
    assert len(await history(engine, workspace)) == 1


@pytest.mark.asyncio
async def test_zero_cost_rejection_overreported_usage_and_request_hold(engine, workspace):
    async def transport(provider, *args):
        if provider.price is None:
            raise ProviderError("provider_auth", rejected=True)
        frame = chat_response()
        frame["usage"]["completion_tokens"] = 100_000_000
        yield frame

    gateway = ModelGateway(engine, single_provider(price=None), transport)
    with pytest.raises(ProviderError, match="provider_auth"):
        await gateway.generate(workspace, PROMPT, uuid4().hex)
    assert (await history(engine, workspace))[0]["charged_nanos"] == 0
    gateway = ModelGateway(engine, single_provider(), transport)
    with pytest.raises(ProviderError, match="budget_exhausted"):
        await gateway.generate(
            workspace, PROMPT.model_copy(update={"max_cost_nanos": 1000}), uuid4().hex
        )
    with pytest.raises(ProviderError, match="usage_limit"):
        await gateway.generate(workspace, PROMPT, uuid4().hex)
    unknown = next(row for row in await history(engine, workspace) if row["state"] == "unknown")
    assert unknown["charged_tokens"] == 4096 and unknown["charged_nanos"] == 8288


@pytest.mark.asyncio
async def test_cancellation_during_settlement_drains_write(engine, workspace, monkeypatch):
    from agentos_server.providers import gateway as module

    start, release = asyncio.Event(), asyncio.Event()
    settle = module.settle

    async def paused(*args):
        start.set()
        await release.wait()
        return await settle(*args)

    monkeypatch.setattr(module, "settle", paused)

    async def transport(*args):
        yield chat_response()

    gateway = ModelGateway(engine, config(), transport)
    task = asyncio.create_task(gateway.generate(workspace, PROMPT, uuid4().hex))
    await asyncio.wait_for(start.wait(), 3)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await history(engine, workspace))[0]["state"] == "settled"


def test_rolling_tokens_release_reconcile_and_wait_for_sufficient_capacity():
    breaker = Breaker()
    first = breaker.record_attempt(1, 40)
    second = breaker.record_attempt(10, 90)
    late = breaker.record_attempt(12, 10)
    breaker.reconcile(second, 110)
    breaker.release(late)
    assert breaker.recent_tokens == 150
    assert breaker.check_state(20, tpm_limit=160, tokens=80) == ("rate_limit_cooldown", 50)
    assert breaker.recent_rpm(62) == 1
    breaker.reconcile(first, 500)
    assert breaker.recent_tokens == 110
    assert breaker.check_state(70, tpm_limit=160, tokens=160) == (None, None)
    assert breaker.recent_tokens == 0
