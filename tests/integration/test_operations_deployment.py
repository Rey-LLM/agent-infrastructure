"""Phase 11 operations: hosted JWT/RBAC auth, verified DB backup/restore, container checks."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import httpx
import jwt
import pytest
from agentos_server.api import create_app
from agentos_server.auth import (
    AuthError,
    HostedIdentityConfig,
    JwtAuthenticator,
    VerifiedPrincipal,
    authorize,
)
from agentos_server.profile import LocalProfile
from test_local_foundation import cli

pytestmark = pytest.mark.foundation
ROOT = Path(__file__).resolve().parents[2]


def _make_jwt(
    secret: str,
    *,
    workspace_id: str = "local",
    sub: str = "alice",
    role: str = "operator",
    iss: str = "https://auth.agentos.local",
    aud: str = "agentos-api",
    exp_offset: int = 300,
) -> str:
    payload = {
        "iss": iss,
        "aud": aud,
        "sub": sub,
        "workspace_id": workspace_id,
        "role": role,
        "exp": int(time.time()) + exp_offset,
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def test_jwt_authenticator_and_rbac_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "super-secret-signing-key-at-least-32-bytes"
    monkeypatch.setenv("AGENTOS_AUTH_TEST_KEY", secret)
    cfg = HostedIdentityConfig(
        issuer="https://auth.agentos.local",
        audience="agentos-api",
        algorithm="HS256",
        secret_env="AGENTOS_AUTH_TEST_KEY",
    )
    auth = JwtAuthenticator(cfg)

    principal = auth.verify(_make_jwt(secret, workspace_id="team-a", sub="bob", role="viewer"))
    assert principal == VerifiedPrincipal(workspace_id="team-a", actor_id="bob", role="viewer")
    assert authorize(principal, "read") is True
    assert authorize(principal, "write") is False
    assert authorize(principal, "approve") is False

    op = auth.verify(_make_jwt(secret, role="operator"))
    assert authorize(op, "write") and authorize(op, "approve") and not authorize(op, "admin")

    # Reject expired, wrong audience, wrong issuer, tampered signature, bad role.
    for bad in (
        _make_jwt(secret, exp_offset=-10),
        _make_jwt(secret, aud="wrong-aud"),
        _make_jwt(secret, iss="https://evil.invalid"),
        _make_jwt("wrong-secret-signing-key-at-least-32-bytes"),
        _make_jwt(secret, role="superuser"),
        "not.a.jwt",
    ):
        with pytest.raises(AuthError) as exc:
            auth.verify(bad)
        assert exc.value.status == 401


@pytest.mark.asyncio
async def test_hosted_app_enforces_jwt_workspace_scope_and_rbac(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = tmp_path / "hosted_local"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    secret = "hosted-test-key-with-sufficient-entropy-32b"
    monkeypatch.setenv("AGENTOS_AUTH_HOSTED", secret)
    cfg = HostedIdentityConfig(
        issuer="https://auth.agentos.local",
        audience="agentos-api",
        secret_env="AGENTOS_AUTH_HOSTED",
        allowed_hosts=("api.agentos.internal",),
    )
    app = create_app(
        LocalProfile.resolve(profile),
        8765,
        hashlib.sha256(b"unused").digest(),
        hosted_auth=cfg,
    )
    viewer_tok = _make_jwt(secret, workspace_id="local", role="viewer")
    op_tok = _make_jwt(secret, workspace_id="local", role="operator")
    other_tok = _make_jwt(secret, workspace_id="other-ws", role="operator")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://api.agentos.internal"
    ) as client:
        # Unauthenticated rejected.
        assert (await client.get("/api/v1/workspaces/local")).status_code == 401
        # Viewer can read own workspace, cannot write memory (403).
        assert (
            await client.get(
                "/api/v1/workspaces/local", headers={"Authorization": f"Bearer {viewer_tok}"}
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/memory",
                headers={"Authorization": f"Bearer {viewer_tok}"},
                json={"content": "blocked", "source": "test"},
            )
        ).status_code == 403
        # Operator can write memory (201).
        assert (
            await client.post(
                "/api/v1/memory",
                headers={"Authorization": f"Bearer {op_tok}"},
                json={"content": "allowed", "source": "test"},
            )
        ).status_code == 201
        # Principal from another workspace cannot read local workspace (404).
        assert (
            await client.get(
                "/api/v1/workspaces/local", headers={"Authorization": f"Bearer {other_tok}"}
            )
        ).status_code == 404


def test_db_backup_and_verified_restore_cli(tmp_path: Path) -> None:
    profile = tmp_path / "backup_profile"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    demo = cli("demo", "--data-dir", str(profile), "--json")
    assert demo.returncode == 0, demo.stderr
    run_id = json.loads(demo.stdout)["run"]["id"]

    backup_file = tmp_path / "snapshots" / "agentos.bak"
    bk = cli("db", "backup", "--data-dir", str(profile), "--output", str(backup_file), "--json")
    assert bk.returncode == 0, bk.stderr
    meta = json.loads(bk.stdout)
    assert meta["status"] == "backed_up" and backup_file.is_file()
    digest = meta["sha256"]

    # Mutate database after backup.
    with closing(sqlite3.connect(profile / "agentos.sqlite3")) as db, db:
        db.execute("UPDATE workspaces SET name = 'Mutated' WHERE id = 'local'")

    # Wrong SHA-256 fails closed without modifying DB.
    bad = cli(
        "db",
        "restore",
        "--data-dir",
        str(profile),
        "--input",
        str(backup_file),
        "--sha256",
        "0" * 64,
    )
    assert bad.returncode == 5 and "mismatch" in bad.stderr.lower()

    # Exact SHA-256 restores original workspace name and demo run.
    ok = cli(
        "db",
        "restore",
        "--data-dir",
        str(profile),
        "--input",
        str(backup_file),
        "--sha256",
        digest,
        "--json",
    )
    assert ok.returncode == 0, ok.stderr
    with closing(sqlite3.connect(profile / "agentos.sqlite3")) as db:
        assert db.execute("SELECT name FROM workspaces WHERE id = 'local'").fetchone() == ("Local",)
        assert db.execute("SELECT id FROM runs WHERE id = ?", (run_id,)).fetchone() == (run_id,)


def test_container_deployment_files_are_hardened() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "USER agentos" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "no-new-privileges:true" in compose
    assert "AGENTOS_DB_PASSWORD:?" in compose
    assert "AGENTOS_AUTH_JWT_SECRET:?" in compose
