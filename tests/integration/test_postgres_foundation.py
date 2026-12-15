import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest
from agentos.runs import RunRequest
from agentos.workflows import WorkflowSpec
from agentos_server.database import (
    WorkspaceRepository,
    audit_records,
    migrate,
    postgres_engine,
    schema_ready,
    storage,
    workspaces,
)
from agentos_server.fixture import ChecklistModel, evaluate
from agentos_server.run_repository import RunRepository
from agentos_server.scheduler import claim, finish
from agentos_server.workflow import compile_workflow
from agentos_server.workflow_repository import WorkflowRepository
from sqlalchemy import select, text
from sqlalchemy.engine import URL, make_url
from test_local_foundation import cli, get
from test_operations_deployment import _make_jwt

pytestmark = pytest.mark.requires_services


@pytest.fixture
def postgres_url() -> URL:
    dsn = os.environ.get("AGENTOS_TEST_POSTGRES_URL")
    if dsn is None:
        pytest.skip("Launch the disposable local instance with scripts/test_postgres.py.")
    url = make_url(dsn)
    if (
        url.drivername != "postgresql+asyncpg"
        or url.host != "127.0.0.1"
        or url.query
        or url.database is None
        or not url.database.startswith("agentos_test_")
    ):
        pytest.fail("PostgreSQL checks require a disposable agentos_test_ database on loopback.")
    return url


@pytest.mark.foundation
@pytest.mark.asyncio
async def test_postgres_migration_and_workspace_scope(postgres_url: URL) -> None:
    own, neighbor = uuid4().hex, uuid4().hex
    async with storage(postgres_engine(postgres_url)) as engine:
        await migrate(engine)
        async with engine.begin() as connection:
            assert await schema_ready(connection)
            assert (await connection.execute(text("SHOW server_version_num"))).scalar_one()
            await connection.execute(
                workspaces.insert(),
                [{"id": own, "name": "Retained"}, {"id": neighbor, "name": "Hidden"}],
            )

    async with storage(postgres_engine(postgres_url)) as engine:
        await migrate(engine)
        async with engine.connect() as connection:
            repository = WorkspaceRepository(connection, own)
            result = await repository.get(own)
            assert result is not None and result.name == "Retained"
            assert await repository.get(neighbor) is None


@pytest.mark.orchestration
@pytest.mark.asyncio
async def test_postgres_publish_once_and_preserve_workspace_boundary(postgres_url: URL) -> None:
    plan = compile_workflow(
        WorkflowSpec.model_validate_json(
            '{"schema_version":1,"output":"note","max_model_calls":1,'
            '"nodes":[{"kind":"fixture_agent","id":"note","required_terms":["migration"]}]}'
        )
    )
    owner, neighbor = uuid4().hex, uuid4().hex
    async with storage(postgres_engine(postgres_url)) as engine:
        await migrate(engine)
        async with engine.begin() as connection:
            await connection.execute(
                workspaces.insert(),
                [{"id": owner, "name": "Owner"}, {"id": neighbor, "name": "Neighbor"}],
            )

        async def publish() -> bool:
            async with engine.begin() as connection:
                return await WorkflowRepository(connection, owner).publish(
                    "notes", plan, actor_id="owner", request_id=uuid4().hex
                )

        results = await asyncio.gather(publish(), publish())
        assert sorted(results) == [False, True]
        async with engine.connect() as connection:
            assert await WorkflowRepository(connection, owner).get("notes", plan.revision)
            assert (
                await WorkflowRepository(connection, neighbor).get("notes", plan.revision) is None
            )
            result = await connection.execute(
                select(audit_records.c.revision).where(audit_records.c.workspace_id == owner)
            )
            assert result.scalar_one() == plan.revision


@pytest.mark.orchestration
@pytest.mark.asyncio
async def test_postgres_workers_cannot_complete_same_fixture(postgres_url: URL) -> None:
    plan = compile_workflow(
        WorkflowSpec.model_validate_json(
            '{"schema_version":1,"output":"note","max_model_calls":1,'
            '"nodes":[{"kind":"fixture_agent","id":"note","required_terms":["migration"]}]}'
        )
    )
    owner = uuid4().hex
    async with storage(postgres_engine(postgres_url)) as engine:
        await migrate(engine)
        async with engine.begin() as connection:
            await connection.execute(workspaces.insert().values(id=owner, name="Owner"))
            await WorkflowRepository(connection, owner).publish(
                "notes", plan, actor_id="owner", request_id=uuid4().hex
            )
            submission = RunRequest(workflow_id="notes", revision=plan.revision)
            run, admitted = await RunRepository(connection, owner).admit(submission, "owner", "run")
            assert admitted
        async with engine.begin() as first:
            lease = await claim(first, "worker1")
            assert lease is not None
            async with engine.begin() as second:
                assert not await claim(second, "worker2")
            assert await lease.reserve(first)
        result = await evaluate(lease.node, lease.inputs, ChecklistModel(), 0)
        async with engine.begin() as db:
            assert await finish(db, lease, result)
        async with engine.connect() as connection:
            repo = RunRepository(connection, owner)
            view = await repo.get(run.id)
            assert view is not None and view.status == "succeeded"
            assert [event.type for event in await repo.events(run.id)] == [
                "run.queued",
                "step.claimed",
                "step.succeeded",
                "run.succeeded",
            ]


@pytest.mark.foundation
def test_hosted_cli_bootstraps_fresh_postgres_and_verifies_access(
    postgres_url: URL, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "agentos_test_" + uuid4().hex

    async def create_database() -> None:
        async with storage(postgres_engine(postgres_url)) as engine, engine.connect() as db:
            await db.execution_options(isolation_level="AUTOCOMMIT")
            await db.execute(text(f'CREATE DATABASE "{name}"'))

    asyncio.run(create_database())
    # The disposable cluster is removed by scripts/test_postgres.py.
    dsn = postgres_url.set(database=name).render_as_string(hide_password=False)
    monkeypatch.setenv("AGENTOS_DATABASE_URL", dsn)
    key = secrets.token_urlsafe(48)
    monkeypatch.setenv("AGENTOS_AUTH_JWT_SECRET", key)
    command = ("db", "migrate", "--profile", "hosted", "--workspace-id", "team-a", "--json")
    for _ in range(2):
        result = cli(*command)
        assert result.returncode == 0
        assert json.loads(result.stdout)["workspace_id"] == "team-a"

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    config = json.loads(
        (Path(__file__).resolve().parents[2] / "deploy/hosted-auth.json").read_text()
    )
    config["allowed_hosts"] = [f"127.0.0.1:{port}"]
    identity = tmp_path / "identity.json"
    identity.write_text(json.dumps(config))
    executable = shutil.which("agentos")
    assert executable is not None
    command_line = [
        executable,
        "serve",
        "--profile",
        "hosted",
        "--hosted-config",
        str(identity),
        "--port",
        str(port),
    ]
    with subprocess.Popen(
        command_line, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ) as app:
        try:
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                assert app.poll() is None, "Hosted server exited before readiness"
                try:
                    if get(port, "/health/ready")[0] == 200:
                        break
                except ConnectionRefusedError:
                    pass
                time.sleep(0.05)
            else:
                pytest.fail("Hosted server never became ready")
            assert get(port, "/api/v1/runs")[0] == 401
            for tenant, expected in (("team-a", 200), ("missing", 404)):
                token = _make_jwt(
                    key, workspace_id=tenant, iss=config["issuer"], aud=config["audience"]
                )
                auth = {"Authorization": "Bearer " + token}
                assert get(port, "/api/v1/workspaces/team-a", auth)[0] == expected
                assert get(port, "/api/v1/runs", auth)[0] == expected
        finally:
            app.terminate()
            app.wait(timeout=10)
