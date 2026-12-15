import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from importlib.resources import files
from pathlib import Path

import pytest
from agentos.workflows import WorkflowSpec
from agentos_server.database import _migration_config, enable_sqlite_wal, sqlite_engine, storage
from agentos_server.profile import LocalProfile
from agentos_server.workflow import compile_workflow
from alembic import command
from test_local_foundation import cli, get, request, server

pytestmark = pytest.mark.orchestration
EXAMPLE = files("agentos_server").joinpath("examples/release_review.json")
REVISIONS = "/api/v1/workflows/release-review/revisions"


def test_versioned_example_compiles() -> None:
    spec = WorkflowSpec.model_validate_json(EXAMPLE.read_bytes())
    result = compile_workflow(spec)
    assert result.execution_order == ("operator-checklist", "user-checklist", "review")


def test_upgrade_retains_existing_profile(tmp_path: Path) -> None:
    profile = LocalProfile.resolve(tmp_path / "existing")
    profile.ensure_directory(create=True)
    profile.provision_token()
    profile.create_database_file()
    enable_sqlite_wal(profile.database)

    async def install_previous_schema() -> None:
        async with storage(sqlite_engine(profile.database)) as engine:
            async with engine.begin() as connection:
                await connection.run_sync(
                    lambda sync: command.upgrade(_migration_config(sync), "0001_workspace")
                )
                await connection.exec_driver_sql(
                    "INSERT INTO workspaces VALUES (?, ?)", ("local", "Existing")
                )

    asyncio.run(install_previous_schema())
    original_token = profile.read_token()
    upgrade = cli("db", "migrate", "--data-dir", str(profile.directory))
    assert upgrade.returncode == 0, upgrade.stderr
    assert profile.read_token() == original_token
    with closing(sqlite3.connect(profile.database)) as db:
        assert db.execute("SELECT name FROM workspaces").fetchall() == [("Existing",)]
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0011_schedule_cron_and_indexes",
        )


def test_publish_and_reload_workflow(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    init = cli("init", "--data-dir", str(profile))
    assert init.returncode == 0, init.stderr
    token = (profile / "local.token").read_text(encoding="ascii").strip()
    auth = {"Authorization": f"Bearer {token}"}
    json_auth = auth | {"Content-Type": "application/json"}
    data = EXAMPLE.read_bytes()
    spec = json.loads(data)
    log = tmp_path / "server.log"
    with server(profile, log) as port:
        openapi = get(port, "/api/v1/openapi.json")[2]
        publication = openapi["paths"]["/api/v1/workflows/{workflow_id}/revisions"]["post"]
        schema_ref = publication["requestBody"]["content"]["application/json"]["schema"]["$ref"]
        assert schema_ref == "#/components/schemas/WorkflowSpec"
        assert "WorkflowSpec" in openapi["components"]["schemas"]
        assert request(port, "POST", REVISIONS, body=data)[0] == 401
        assert request(port, "POST", REVISIONS, auth, data)[0] == 415
        assert request(port, "POST", REVISIONS, json_auth, b" " * (32 * 1024 + 1))[0] == 413
        assert (
            request(port, "POST", REVISIONS, json_auth, b'{"schema_version":1,"schema_version":1}')[
                0
            ]
            == 422
        )
        assert (
            request(port, "POST", REVISIONS.replace("release-review", "invalid!"), json_auth, data)[
                0
            ]
            == 422
        )

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(request, port, "POST", REVISIONS, json_auth, data)
            second = executor.submit(
                request,
                port,
                "POST",
                REVISIONS,
                json_auth,
                json.dumps(spec, sort_keys=True).encode(),
            )
            responses = sorted([first.result(), second.result()], key=lambda item: item[0])
        retained, location = responses[1][2], responses[1][1]["location"]
        assert [item[0] for item in responses] == [200, 201]
        assert responses[0][2] == retained
        yaml_auth = auth | {"Content-Type": "application/yaml"}
        yaml_spec = b"""schema_version: 1
output: test
max_model_calls: 1
nodes:
  - kind: fixture_agent
    id: test
    required_terms: [rollback]
"""
        assert request(port, "POST", REVISIONS, yaml_auth, yaml_spec + b"output: test\n")[0] == 422
        assert request(port, "POST", REVISIONS, yaml_auth, b"test: &a [*a]")[0] == 422
        validate = REVISIONS.replace("/revisions", "/validate")
        assert request(port, "POST", validate, yaml_auth, yaml_spec)[0] == 200
        assert get(port, location)[0] == 401
        assert get(port, location, auth)[2] == retained

        for invalid, code in (
            (spec | {"schema_version": 2}, "invalid_request"),
            (spec | {"schema_version": True}, "invalid_request"),
            (spec | {"schema_version": 1.0}, "invalid_request"),
            (spec | {"max_model_calls": 1}, "model_budget"),
            (spec | {"output": "operator-checklist"}, "unused_node"),
            (spec | {"nodes": [*spec["nodes"], spec["nodes"][0]]}, "duplicate_node"),
            (spec | {"unexpected_instruction": "inert-value"}, "invalid_request"),
        ):
            status, _, error = request(
                port, "POST", REVISIONS, json_auth, json.dumps(invalid).encode()
            )
            assert status == 422 and error["code"] == code
            assert "inert-value" not in json.dumps(error)
        cycle = spec | {
            "nodes": [
                spec["nodes"][0],
                {"kind": "join", "id": "other", "depends_on": ["review", "operator-checklist"]},
                {"kind": "join", "id": "review", "depends_on": ["other", "operator-checklist"]},
            ]
        }
        status, _, error = request(port, "POST", REVISIONS, json_auth, json.dumps(cycle).encode())
        assert status == 422 and error["code"] == "cyclic_workflow"
        changed = spec | {"max_model_calls": 3}
        status, _, revised = request(
            port, "POST", REVISIONS, json_auth, json.dumps(changed).encode()
        )
        assert status == 201 and revised["revision"] != retained["revision"]

    with closing(sqlite3.connect(profile / "agentos.sqlite3")) as db:
        audits = db.execute(
            "SELECT action, workspace_id, actor_id, revision FROM audit_records"
        ).fetchall()
        assert set(audits) == {
            ("workflow.published", "local", "local-owner", retained["revision"]),
            ("workflow.published", "local", "local-owner", revised["revision"]),
        }
    with server(profile, log) as port:
        assert get(port, location, auth)[2] == retained
        assert get(port, location.replace("release-review", "other"), auth)[0] == 404
