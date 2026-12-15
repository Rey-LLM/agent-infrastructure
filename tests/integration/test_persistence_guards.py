"""Use inert synthetic content and disposable databases only."""

import hashlib
import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from agentos_server.backup import backup_profile_database, restore_profile_database
from agentos_server.database import trace_spans, workspaces
from agentos_server.guards import redact_secrets
from agentos_server.observability import TraceRepository
from agentos_server.profile import LocalProfile, LocalProfileError
from sqlalchemy import select
from test_local_foundation import cli, get, request, server
from test_postgres_foundation import postgres_url as postgres_url
from test_scheduler import engine as engine

pytestmark = pytest.mark.security_approval


def block(label="EC", *, end=True):
    key = f"{label} PRIVATE KEY" if label else "PRIVATE KEY"
    return f"-----BEGIN {key}-----\r\nINERT-FIRST\nINERT-SECOND\n" + (
        f"-----END {key}-----" if end else ""
    )


def test_redact_whole_private_blocks_and_truncated_legacy():
    marker = "[REDACTED:pem_private_key]"
    for label in ["", "EC", "OPENSSH", "ENCRYPTED", "RSA"]:
        assert redact_secrets("a" + block(label) + "b" + block()) == f"a{marker}b{marker}"
        assert redact_secrets(block(label, end=False)) == marker
    assert redact_secrets(marker + "\nINERT-SECOND\n-----END PRIVATE KEY-----") == marker


@pytest.mark.asyncio
async def test_redaction_before_sql_and_at_otlp_export(engine):
    workspace, trace_id = uuid4().hex, uuid4().hex
    async with engine.begin() as db:
        await db.execute(workspaces.insert().values(id=workspace, name="Guard"))
        traces = TraceRepository(db, workspace)
        await traces.record_span(
            trace_id=trace_id,
            name=block(),
            kind="step",
            status="ok",
            started_at=1,
            ended_at=2,
            attributes={"info": block(), block(): "drop", "safe": 123},
        )
        stored = (
            await db.execute(select(trace_spans).where(trace_spans.c.workspace_id == workspace))
        ).one()
        assert "INERT" not in str(stored)
        assert stored.attributes["safe"] == 123
        await db.execute(
            trace_spans.update()
            .where(trace_spans.c.workspace_id == workspace)
            .values(
                attributes={
                    "legacy": "[REDACTED:pem_private_key]\nINERT-SECOND\n-----END PRIVATE KEY-----"
                }
            )
        )
        assert "INERT" not in str(await traces.export_otlp(trace_id))


def test_credential_rejection_before_persistence(tmp_path):
    profile = tmp_path / "profile"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    token = (profile / "local.token").read_text().strip()
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
    graph = {
        "schema_version": 1,
        "nodes": [{"kind": "fixture_agent", "id": "check", "required_terms": [block("")]}],
        "output": "check",
        "max_model_calls": 1,
    }
    with server(profile, tmp_path / "log") as port:
        for method, path, body in [
            ("PATCH", "state/review", {"expected_revision": 0, "changes": {"summary": block()}}),
            ("POST", "workflows/example/revisions", graph),
            ("POST", "memory", {"source": "test", "content": "Bearer\n" + "x" * 38}),
        ]:
            code, _, problem = request(
                port, method, "/api/v1/" + path, headers, json.dumps(body).encode()
            )
            assert code == 422 and problem["code"] == "secret_detected", problem
            assert "INERT" not in str(problem)
        assert get(port, "/api/v1/state/review", headers)[0] == 404
    assert "INERT" not in (tmp_path / "log").read_text()


def test_restore_rejects_valid_non_agentos_sqlite_and_stale_head(tmp_path):
    profile = LocalProfile.resolve(tmp_path / "profile")
    assert cli("init", "--data-dir", str(profile.directory)).returncode == 0
    original = profile.database.read_bytes()
    with profile.exclusive():
        for target in [profile.database, profile.token_file]:
            with pytest.raises(LocalProfileError):
                backup_profile_database(profile, target)
        unrelated = tmp_path / "unrelated.sqlite3"
        with closing(sqlite3.connect(unrelated)) as db:
            db.execute("CREATE TABLE unrelated(id INTEGER)")
        stale, _, _ = backup_profile_database(profile, tmp_path / "old.sqlite3")
        with closing(sqlite3.connect(stale)) as db, db:
            db.execute("UPDATE alembic_version SET version_num='old'")
        for candidate in [unrelated, stale]:
            with pytest.raises(LocalProfileError):
                restore_profile_database(
                    profile, candidate, hashlib.sha256(candidate.read_bytes()).hexdigest()
                )
            assert profile.database.read_bytes() == original
        assert not list(profile.directory.glob("*.restore*"))
