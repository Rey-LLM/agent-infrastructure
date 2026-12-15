"""Opt-in trusted entry points must pass review before import or dispatch."""

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest
from agentos.workflows import WorkflowSpec
from agentos_server.broker import ToolRegistry, inspect_tools
from agentos_server.fixture import ChecklistModel
from agentos_server.fixture_worker import run_one
from agentos_server.plugins import activate
from agentos_server.profile import LocalProfile, LocalProfileError
from agentos_server.run_repository import RunRepository
from agentos_server.workflow import InvalidWorkflow, compile_workflow
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine
from test_scheduler import submit
from test_tool_broker import spec

pytestmark = pytest.mark.mcp_tools
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "plugin"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    profile = LocalProfile.resolve(tmp_path / "local")
    profile.ensure_directory(create=True)
    site = tmp_path / "site"
    dist = site / "agentos_example_notes-1.0.0.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text("Name: agentos-example-notes\nVersion: 1.0.0\n")
    (dist / "entry_points.txt").write_text(
        "[agentos.trusted_tools]\nplugin_notes = agentos_example_notes:read\n"
    )
    (dist / "RECORD").write_text("agentos_example_notes.py,,\n")
    source = site / "agentos_example_notes.py"
    source.write_bytes((EXAMPLE / source.name).read_bytes())
    monkeypatch.syspath_prepend(str(site))
    approval = json.loads((EXAMPLE / "approval.json").read_bytes())["plugins"][0]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == approval["source_sha256"]

    def configure(*entries):
        settings = profile.directory / "plugins.json"
        settings.write_text(json.dumps({"plugins": entries}), encoding="utf8")
        if os.name != "nt":
            settings.chmod(0o600)

    try:
        yield profile, source, approval, configure
    finally:
        sys.modules.pop("agentos_example_notes", None)


@pytest.mark.parametrize("invalid", ["version", "entry", "duplicate", "api", "source", "missing"])
def test_reject_before_import(installed, invalid):
    profile, source, approval, configure = installed
    if invalid == "version":
        configure(approval | {"version": "2.0.0"})
    if invalid == "entry":
        configure(approval | {"entry_point": "agentos_example_notes:other"})
    if invalid == "duplicate":
        configure(approval, approval)
    if invalid == "api":
        configure(approval | {"api_version": 2})
    if invalid == "source":
        source.write_text("# Unapproved change")
        configure(approval)
    registry = ToolRegistry()
    with pytest.raises(LocalProfileError):
        activate(profile, registry)
    assert "agentos_example_notes" not in sys.modules
    assert "plugin_notes" not in registry.handlers


def test_unpinned_tool_rejected():
    graph = WorkflowSpec.model_validate_json(json.dumps(spec(tools=["plugin_notes"])))
    with pytest.raises(InvalidWorkflow, match="Pin the approved"):
        compile_workflow(graph)


@pytest.mark.asyncio
async def test_pinned_plugin_dispatch(engine, installed):
    profile, source, approval, configure = installed
    configure(approval)
    registry = ToolRegistry()
    activate(profile, registry)
    tool = registry.manifests["plugin_notes"]
    assert tool.plugin.name == "plugin_notes" and tool.effect == "read"
    graph = spec(tools=[tool.name], tool_revision=tool.digest, required_terms=["rollback"])
    for installed_registry, outcome in [(registry, "succeeded"), (ToolRegistry(), "failed")]:
        key = await submit(engine, graph)
        assert await run_one(engine, "worker", ChecklistModel(), installed_registry)
        async with engine.connect() as db:
            view = await RunRepository(db, key.workspace).get(key.run_id)
            assert view.status == outcome
            (op,) = await inspect_tools(db, key)
            if outcome == "failed":
                assert op.state == "rejected" and not op.dispatched_at
            else:
                assert op.state == "succeeded" and view.result.findings[0].present
