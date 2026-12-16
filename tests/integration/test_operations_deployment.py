"""Phase 11 operations: hosted JWT/RBAC auth, verified DB backup/restore, container checks."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
import tomllib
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
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from ruamel.yaml import YAML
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
    context = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert context[0] == "**"
    for package in ("agentos-client", "agentos-server"):
        directory = ROOT / "packages" / package
        metadata = tomllib.loads((directory / "pyproject.toml").read_text(encoding="utf-8"))
        for filename in ("pyproject.toml", metadata["project"]["readme"], "LICENSE"):
            assert (directory / filename).is_file()
            assert f"!packages/{package}/{filename}" in context
    assert "USER agentos" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "no-new-privileges:true" in compose
    assert "AGENTOS_DB_PASSWORD:?" in compose
    assert "AGENTOS_AUTH_JWT_SECRET:?" in compose

    resources = YAML(typ="safe").load(compose)["services"]
    server = resources["agentos"]
    assert server["command"][:3] == ["serve", "--profile", "hosted"]
    assert "--hosted-config" in server["command"]
    assert server["ports"] == ["127.0.0.1:8765:8765"]
    assert server["read_only"]
    assert resources["migrate"]["command"][:4] == ["db", "migrate", "--profile", "hosted"]
    assert "AGENTOS_AUTH_JWT_SECRET" not in resources["migrate"]["environment"]
    assert "ports" not in resources["postgres"]
    assert "/health/ready" in dockerfile
    HostedIdentityConfig.model_validate_json((ROOT / "deploy/hosted-auth.json").read_bytes())


def test_hosted_cli_fails_closed_and_redacts_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private = secrets.token_hex(32)
    monkeypatch.setenv("AGENTOS_DATABASE_URL", "postgresql+asyncpg://localhost:" + private)
    command = ("db", "migrate", "--profile", "hosted")
    assert cli(*command).returncode == 2
    assert cli(*command, "--workspace-id", "../outside").returncode == 2
    failure = cli(*command, "--workspace-id", "team-a")
    assert failure.returncode == 5
    assert private not in failure.stderr + failure.stdout
    identity = tmp_path / "auth.json"
    identity.write_text(json.dumps({"unknown": private}))
    serve = ("serve", "--profile", "hosted", "--hosted-config", str(identity))
    failure = cli(*serve)
    assert failure.returncode == 5 and "verification key" in failure.stderr
    assert private not in failure.stderr + failure.stdout
    assert cli(*serve, "--enable-ui").returncode == 2
    identity.write_bytes((ROOT / "deploy/hosted-auth.json").read_bytes())
    monkeypatch.setenv("AGENTOS_AUTH_JWT_SECRET", "short")
    assert "verification key" in cli(*serve).stderr


def test_rsa_verification_uses_public_key_only(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = HostedIdentityConfig(
        issuer="issuer", audience="api", algorithm="RS256", secret_env="AGENTOS_AUTH_RSA_TEST"
    )
    auth = JwtAuthenticator(cfg)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    monkeypatch.setenv(cfg.secret_env, public.decode())
    auth.check_configuration()
    token = jwt.encode(
        {
            "iss": "issuer",
            "aud": "api",
            "sub": "alice",
            "workspace_id": "ops",
            "role": "viewer",
            "exp": int(time.time()) + 60,
        },
        key,
        algorithm="RS256",
    )
    assert auth.verify(token) == VerifiedPrincipal("ops", "alice", "viewer")
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    monkeypatch.setenv(cfg.secret_env, private.decode())
    with pytest.raises(AuthError):
        auth.check_configuration()
