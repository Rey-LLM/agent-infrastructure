import asyncio
import os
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
