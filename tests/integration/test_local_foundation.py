import http.client
import json
import os
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from agentos_server.database import verify_sqlite_version
from agentos_server.profile import LocalProfileError

pytestmark = pytest.mark.foundation


def write_private_json(path: Path, payload: object) -> Path:
    """Write a JSON config file with owner-only permissions (0o600 on POSIX)."""
    encoded = json.dumps(payload).encode("utf-8")
    if os.name == "nt":
        path.write_bytes(encoded)
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, encoded)
        finally:
            os.close(fd)
        path.chmod(0o600)
    return path


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    executable = shutil.which("agentos")
    assert executable is not None
    return subprocess.run([executable, *args], capture_output=True, text=True, timeout=15)


def get(
    port: int, path: str, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], dict]:
    return request(port, "GET", path, headers)


def request(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], dict]:
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as client:
        client.request(method, path, body=body, headers=headers or {})
        response = client.getresponse()
        return response.status, dict(response.getheaders()), json.loads(response.read())


@contextmanager
def server(profile: Path, log_path: Path, *extra: str) -> Iterator[int]:
    executable = shutil.which("agentos")
    assert executable is not None
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                executable,
                "serve",
                "--port",
                "0",
                "--profile",
                "local",
                "--data-dir",
                str(profile),
                *extra,
            ],
            stdout=log,
            stderr=log,
        )
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                contents = log_path.read_text(encoding="utf-8")
                if process.poll() is not None:
                    pytest.fail(f"Server exited before readiness: {contents}")
                for line in contents.splitlines():
                    if not line.startswith('{"event": "server_starting"'):
                        continue
                    port = int(json.loads(line)["port"])
                    try:
                        status = get(port, "/health/live")[0]
                    except ConnectionRefusedError:
                        continue
                    if status == 200:
                        yield port
                        return
                time.sleep(0.03)
            pytest.fail("AgentOS HTTP listener did not start.")
        finally:
            process.terminate()
            process.wait(timeout=10)


def test_local_lifecycle_and_http_boundary(tmp_path: Path) -> None:
    profile = tmp_path / "local"
    options = ("--profile", "local", "--data-dir", str(profile), "--json")
    fresh = cli("doctor", *options)
    assert fresh.returncode == 0 and json.loads(fresh.stdout)["status"] == "init_required"
    assert not profile.exists()
    init = cli("init", *options)
    assert init.returncode == 0, init.stderr
    assert json.loads(init.stdout) == {
        "profile": "local",
        "status": "ready",
        "schema": "0012_agent_studio_teams_arena",
    }
    ready = cli("doctor", *options)
    assert ready.returncode == 0, ready.stderr
    assert json.loads(ready.stdout)["status"] == "ready"
    token_file = profile / "local.token"
    token = token_file.read_text(encoding="ascii").strip()
    auth = {"Authorization": f"Bearer {token}"}
    path = "/api/v1/workspaces/local"
    log = tmp_path / "api.log"
    with closing(sqlite3.connect(profile / "agentos.sqlite3")) as db, db:
        db.execute("UPDATE workspaces SET name=? WHERE id=?", ("Retained", "local"))
        db.execute("INSERT INTO workspaces VALUES (?, ?)", ("neighbor", "Private"))
    with server(profile, log) as port:
        assert get(port, "/health/live")[2] == {"status": "live"}
        assert get(port, "/health/ready")[2] == {"status": "ready"}
        openapi = get(port, "/api/v1/openapi.json")[2]
        operation = openapi["paths"]["/api/v1/workspaces/{workspace_id}"]["get"]
        assert operation["security"] == [{"HTTPBearer": []}]
        assert "application/problem+json" in operation["responses"]["422"]["content"]
        assert "application/json" not in operation["responses"]["422"]["content"]
        assert get(port, path)[0] == 401

        fake = "a" * 43
        status, headers, body = get(
            port, f"{path}?unexpected={fake}", {"Authorization": f"Bearer {fake}"}
        )
        assert status == 401 and headers["content-type"] == "application/problem+json"
        assert headers["www-authenticate"] == "Bearer"
        assert headers["cache-control"] == "no-store"
        assert body["status"] == status and body["code"] == "unauthenticated"
        assert headers["x-request-id"] == body["request_id"]
        assert fake not in json.dumps(body)
        assert get(port, path, auth | {"Host": "local.invalid"})[0] == 400
        assert get(port, path, auth | {"Origin": "http://local.invalid"})[0] == 403
        assert get(port, path, auth | {"X-Forwarded-For": "127.0.0.1"})[0] == 400
        assert get(port, f"/api/v1/workspaces/{fake}!", auth)[0] == 422
        assert get(port, "/api/v1/workspaces/neighbor", auth)[0] == 404
        assert get(port, "/api/v1/workspaces/missing", auth)[0] == 404
        same_origin = auth | {"Origin": f"http://127.0.0.1:{port}"}
        assert get(port, path, same_origin)[2] == {"id": "local", "name": "Retained"}
        concurrent = cli("db", "migrate", *options)
        assert concurrent.returncode == 5 and "using this profile" in concurrent.stderr
    assert token not in log.read_text(encoding="utf-8")
    assert fake not in log.read_text(encoding="utf-8")

    upgrade = cli("db", "migrate", *options)
    assert upgrade.returncode == 0, upgrade.stderr
    assert token_file.read_text(encoding="ascii").strip() == token
    with server(profile, log) as port:
        assert get(port, path, auth)[2] == {"id": "local", "name": "Retained"}
        with closing(sqlite3.connect(profile / "agentos.sqlite3")) as db, db:
            db.execute("UPDATE alembic_version SET version_num=?", ("unexpected",))
        assert get(port, "/health/live")[0] == 200
        status, _, body = get(port, "/health/ready")
        assert status == 503 and body["code"] == "not_ready"


@pytest.mark.parametrize(
    ("args", "diagnostic"),
    [
        (("serve", "--profile", "hosted"), "Hosted profile requires hosted identity"),
        (("serve", "--host", "0.0.0.0"), "--host 127.0.0.1"),
        (("serve", "--port", "65536"), "--port from 0 to 65535"),
        (("doctor", "--profile", "example"), "invalid choice"),
    ],
)
def test_invalid_configuration(args: tuple[str, ...], diagnostic: str) -> None:
    result = cli(*args)
    assert result.returncode == 2
    assert diagnostic in result.stderr


def test_unsafe_directory_and_unready_schema(tmp_path: Path) -> None:
    path = tmp_path / "unsafe"
    path.mkdir(mode=0o755)
    result = cli("init", "--data-dir", str(path))
    assert result.returncode == 5 and "owner-only permissions" in result.stderr
    assert list(path.iterdir()) == []
    path = tmp_path / "profile"
    init = cli("init", "--data-dir", str(path))
    assert init.returncode == 0, init.stderr
    with closing(sqlite3.connect(path / "agentos.sqlite3")) as db, db:
        db.execute("UPDATE alembic_version SET version_num=?", ("unexpected",))
    result = cli("serve", "--data-dir", str(path))
    assert result.returncode == 5 and "Run agentos db migrate" in result.stderr


@pytest.mark.parametrize("version", [(3, 44, 6), (3, 50, 7), (3, 51, 3), (3, 55, 0)])
def test_fixed_sqlite_versions(version: tuple[int, ...]) -> None:
    verify_sqlite_version(version)


@pytest.mark.parametrize("version", [(3, 44, 5), (3, 49, 1), (3, 50, 6), (3, 51, 2)])
def test_reject_vulnerable_sqlite_versions(version: tuple[int, ...]) -> None:
    with pytest.raises(LocalProfileError, match="WAL reset fix"):
        verify_sqlite_version(version)
