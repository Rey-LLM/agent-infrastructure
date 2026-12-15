import os
from uuid import uuid4

import pytest
from agentos_server.database import (
    WorkspaceRepository,
    migrate,
    postgres_engine,
    schema_ready,
    storage,
    workspaces,
)
from sqlalchemy import text
from sqlalchemy.engine import make_url

pytestmark = [pytest.mark.foundation, pytest.mark.requires_services]


@pytest.mark.asyncio
async def test_postgres_migration_and_workspace_scope() -> None:
    dsn = os.environ.get("AGENTOS_TEST_POSTGRES_URL")
    if dsn is None:
        pytest.skip("Launch the disposable local instance with scripts/test_postgres.py.")
    url = make_url(dsn)
    if (
        url.drivername != "postgresql+asyncpg"
        or url.host != "127.0.0.1"
        or url.database is None
        or not url.database.startswith("agentos_test_")
    ):
        pytest.fail("PostgreSQL checks require a disposable agentos_test_ database on loopback.")

    own, neighbor = uuid4().hex, uuid4().hex
    async with storage(postgres_engine(url)) as engine:
        await migrate(engine)
        async with engine.begin() as connection:
            assert await schema_ready(connection)
            assert (await connection.execute(text("SHOW server_version_num"))).scalar_one()
            await connection.execute(
                workspaces.insert(),
                [{"id": own, "name": "Retained"}, {"id": neighbor, "name": "Hidden"}],
            )

    async with storage(postgres_engine(url)) as engine:
        await migrate(engine)
        async with engine.connect() as connection:
            repository = WorkspaceRepository(connection, own)
            result = await repository.get(own)
            assert result is not None and result.name == "Retained"
            assert await repository.get(neighbor) is None
