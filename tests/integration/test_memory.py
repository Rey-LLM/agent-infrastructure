"""Session and memory boundary checks in disposable profiles and real SQL transactions."""

import asyncio
import http.client
import json
import os
import socket
import subprocess
import time
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from agentos.memory import MemoryQuery, MemoryWrite, StatePatch
from agentos.models import ModelRequest
from agentos_server.database import memories, state_revisions, workspaces
from agentos_server.fixture import ChecklistModel
from agentos_server.fixture_worker import run_one
from agentos_server.memory import Conflict, MemoryStore, Missing, merge
from agentos_server.run_repository import RunRepository
from agentos_server.vector import Qdrant, project_batch, retrieve
from pydantic import ValidationError
from sqlalchemy import select
from test_local_foundation import cli, get, request, server
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine
from test_scheduler import submit

pytestmark = pytest.mark.memory_state


def test_api_restart_state_retrieval_deletion(tmp_path):
    profile = tmp_path / "profile"
    init = cli("init", "--data-dir", str(profile))
    assert init.returncode == 0, init.stderr
    credential = (profile / "local.token").read_text().strip()
    headers = {"Authorization": "Bearer " + credential, "Content-Type": "application/json"}
    log = tmp_path / "server.log"
    memory = "/api/v1/memory"
    state = "/api/v1/state/review"
    record = b'{"content":"release notes missing rollback","source":"checklist"}'
    update = b'{"expected_revision":0,"changes":{"topic":"release"}}'
    with server(profile, log) as port:
        assert request(port, "POST", memory, {}, record)[0] == 401
        status, meta, item = request(port, "POST", memory, headers, record)
        assert status == 201 and item["trust"] == "untrusted"
        url = meta["location"]
        assert request(port, "PATCH", state, headers, update)[0] == 200
        assert request(port, "PATCH", state, headers, update)[0] == 409
        assert request(port, "PATCH", state, headers, update.replace(b"topic", b"role"))[0] == 422
    with server(profile, log) as port:
        assert get(port, state, headers)[2]["fields"] == {"topic": "release"}
        assert get(port, url, headers)[2] == item
        search = b'{"query":"rollback","mode":"vector"}'
        found = request(port, "POST", memory + "/search", headers, search)[2]
        assert found == {"mode": "lexical", "degraded": True, "items": [item]}
        assert request(port, "DELETE", url, headers)[0] == 428
        guard = headers | {"If-Match": meta["etag"]}
        assert request(port, "PUT", url, guard, record)[2]["revision"] == 2
        assert request(port, "DELETE", url, guard)[0] == 409
        assert request(port, "DELETE", url, headers | {"If-Match": '"2"'})[0] == 200
        assert get(port, url, headers)[0] == 404
        assert not request(port, "POST", memory + "/search", headers, search)[2]["items"]
    assert "rollback" not in log.read_text()
    with pytest.raises(ValidationError):
        ModelRequest(route="external", classification="public", prompt="x", memory_query="rollback")


@pytest.mark.asyncio
async def test_merge_and_tenant_fences(engine):
    tenant, neighbor = uuid4().hex, uuid4().hex
    async with engine.begin() as db:
        await db.execute(
            workspaces.insert(), [{"id": name, "name": "Workspace"} for name in (tenant, neighbor)]
        )
        item = await MemoryStore(db, tenant, "a").create(
            MemoryWrite(content="Check recovery", source="test", indexable=True)
        )
        for scope, actor in [(neighbor, "a"), (tenant, "b")]:
            store = MemoryStore(db, scope, actor)
            with pytest.raises(Missing):
                await store.get(item.id)
            assert await store.recheck([(item.id, 1)], 1) == []
            assert not await store.lexical(MemoryQuery(query="recovery"))
        await db.execute(memories.update().where(memories.c.id == item.id).values(expires_at=0))
        with pytest.raises(Missing):
            await MemoryStore(db, tenant, "a").get(item.id)
    await project_batch(engine, None)

    async def patch(key, value):
        async with engine.begin() as db:
            return await MemoryStore(db, tenant, "a").apply(
                "run", StatePatch(expected_revision=0, changes={key: value}, merge_disjoint=True)
            )

    await asyncio.gather(patch("topic", "safe"), patch("cursor", "abc"))
    with pytest.raises(Conflict):
        await patch("cursor", "stale")
    async with engine.connect() as db:
        store = MemoryStore(db, tenant, "a")
        current = await store.load("run")
        rebuilt = {}
        for change in await db.scalars(
            select(state_revisions.c.patch)
            .where(store.session("run"))
            .order_by(state_revisions.c.revision)
        ):
            rebuilt = merge(rebuilt, change)
        assert current.fields == rebuilt == {"topic": "safe", "cursor": "abc"}
        assert current.revision == 2 and await MemoryStore(db, tenant, "b").load("run") is None
        assert await db.scalar(select(memories.c.content).where(memories.c.id == item.id)) is None


@pytest.mark.asyncio
async def test_offline_memory_workflow(engine):
    example = files("agentos_server").joinpath("examples/memory_review.json")
    key = await submit(engine, json.loads(example.read_bytes()))
    async with engine.begin() as db:
        for owner, term in [("owner", "rollback"), ("other", "recovery")]:
            await MemoryStore(db, key.workspace, owner).create(
                MemoryWrite(content=f"runbook private text {term}", source="notes")
            )
    assert await run_one(engine, "worker", ChecklistModel())
    async with engine.connect() as db:
        view = await RunRepository(db, key.workspace).get(key.run_id)
        assert view.status == "succeeded"
        assert [f.present for f in view.result.findings] == [True, False]
        assert "private text" not in view.model_dump_json()


@pytest.fixture
def vector_service(tmp_path):
    binary = os.environ.get("AGENTOS_TEST_QDRANT_BIN")
    if not binary:
        pytest.skip("Set AGENTOS_TEST_QDRANT_BIN to a local Qdrant executable")
    assert Path(binary).is_file()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    settings = tmp_path / "test.yaml"
    settings.write_text(
        "service:\n  host: 127.0.0.1\n  http_port: " + str(port) + "\n  grpc_port: null\n"
        "telemetry_disabled: true\n",
        encoding="utf8",
    )
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("QDRANT")}
    with (tmp_path / "qdrant.log").open("wb") as log:
        process = subprocess.Popen(
            [binary, "--config-path", str(settings), "--disable-telemetry"],
            stdout=log,
            stderr=log,
            cwd=tmp_path,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    pytest.fail("Qdrant failed to start")
                try:
                    with closing(
                        http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                    ) as client:
                        client.request("GET", "/readyz")
                        ready = client.getresponse().status == 200
                except OSError:
                    ready = False
                if ready:
                    yield Qdrant(port)
                    return
                time.sleep(0.05)
            pytest.fail("Qdrant readiness timed out")
        finally:
            process.terminate()
            process.wait(timeout=8)


@pytest.mark.requires_services
@pytest.mark.asyncio
async def test_qdrant_projection_and_live_sql_recheck(engine, vector_service):
    index = vector_service
    tenant = uuid4().hex
    query = MemoryQuery(query="release", mode="vector")
    async with engine.begin() as db:
        await db.execute(workspaces.insert().values(id=tenant, name="Vector"))
        store = MemoryStore(db, tenant, "a")
        item = await store.create(
            MemoryWrite(content="release notes", source="test", indexable=True)
        )
        await store.create(MemoryWrite(content="release internal", source="test"))
    assert await project_batch(engine, index) >= 2
    assert (await retrieve(engine, tenant, "a", query, index)).items == [item]
    assert (await retrieve(engine, tenant, "b", query, index)).items == []
    async with engine.begin() as db:
        await MemoryStore(db, tenant, "a").rebuild()
    assert await project_batch(engine, index) >= 2
    async with engine.begin() as db:
        await MemoryStore(db, tenant, "a").change(item.id, 1, None)
    assert await index.search(tenant, "a", query) == [(item.id, 1)]
    assert not (await retrieve(engine, tenant, "a", query, index)).items
    await project_batch(engine, index)
    assert not await index.search(tenant, "a", query)


@pytest.mark.requires_services
def test_projection_worker_restart_and_outage(vector_service, tmp_path):
    profile = tmp_path / "profile"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    credential = (profile / "local.token").read_text().strip()
    headers = {"Authorization": "Bearer " + credential, "Content-Type": "application/json"}
    log = tmp_path / "server.log"
    api = "/api/v1/memory"
    status = api + "/index/status"
    search = b'{"query":"runbook","mode":"vector"}'
    content = b'{"content":"runbook for recovery","source":"operator","indexable":true}'
    # Keep the port bound without listening to simulate an unreachable index.
    with socket.socket() as outage:
        outage.bind(("127.0.0.1", 0))
        with server(profile, log, "--qdrant-port", str(outage.getsockname()[1])) as port:
            code, meta, item = request(port, "POST", api, headers, content)
            assert code == 201
            result = request(port, "POST", api + "/search", headers, search)[2]
            assert result == {"mode": "lexical", "degraded": True, "items": [item]}
            assert get(port, status, headers)[2]["pending"] == 1
    with server(profile, log, "--qdrant-port", str(urlsplit(vector_service.url).port)) as port:

        def drained():
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                state = get(port, status, headers)[2]
                if state["enabled"] and not state["pending"]:
                    return
                time.sleep(0.1)
            pytest.fail("Projection did not catch up")

        drained()
        assert request(port, "POST", api + "/search", headers, search)[2] == {
            "mode": "vector",
            "degraded": False,
            "items": [item],
        }
        assert request(port, "POST", api + "/rebuild", headers)[0] == 202
        drained()
        revoke = headers | {"If-Match": meta["etag"]}
        assert (
            request(port, "PUT", meta["location"], revoke, content.replace(b"true", b"false"))[0]
            == 200
        )
        assert not request(port, "POST", api + "/search", headers, search)[2]["items"]
        drained()
        assert not request(port, "POST", api + "/search", headers, search)[2]["items"]
