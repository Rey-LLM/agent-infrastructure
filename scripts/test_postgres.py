"""Run the PostgreSQL integration lane against a disposable loopback cluster."""

import argparse
import os
import secrets
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, help="Directory containing PostgreSQL binaries")
    args = parser.parse_args()
    search_path = None if args.bin is None else str(args.bin.resolve())
    binaries = {}
    for name in ("initdb", "pg_ctl", "createdb"):
        executable = shutil.which(name, path=search_path)
        if executable is None:
            parser.error(f"Could not find {name}. Provide --bin with local PostgreSQL binaries.")
        binaries[name] = executable

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("PG") and key != "AGENTOS_TEST_POSTGRES_URL"
    }
    password = secrets.token_urlsafe(32)
    database = f"agentos_test_{secrets.token_hex(8)}"
    user = "agentos_test"
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

    def run(name: str, *options: str, timeout: int = 45) -> None:
        subprocess.run(
            [binaries[name], *options], env=env, timeout=timeout, check=True, creationflags=flags
        )

    with TemporaryDirectory(prefix="agentos-postgres-") as root:
        temporary = Path(root)
        data = str(temporary / "data")
        password_file = temporary / "password"
        fd = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(f"{password}\n")
        try:
            run(
                "initdb",
                "-D",
                data,
                "--username",
                user,
                "--auth=scram-sha-256",
                "--pwfile",
                str(password_file),
                "--locale=C",
                "--encoding=UTF8",
            )
        finally:
            password_file.unlink()
        options = f"-h 127.0.0.1 -p {port} -c unix_socket_directories="
        try:
            run(
                "pg_ctl",
                "-D",
                data,
                "-w",
                "-t",
                "20",
                "-l",
                str(temporary / "server.log"),
                "-o",
                options,
                "start",
            )
            env["PGPASSWORD"] = password
            run("createdb", "-h", "127.0.0.1", "-p", str(port), "-U", user, database)
            del env["PGPASSWORD"]
            env["AGENTOS_TEST_POSTGRES_URL"] = (
                f"postgresql+asyncpg://{user}:{password}@127.0.0.1:{port}/{database}"
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-m",
                    "(foundation or orchestration or providers or memory_state or mcp_tools "
                    "or security_approval or evaluation_observability or recovery_replay) "
                    "and requires_services",
                    "-q",
                ],
                env=env,
                timeout=240,
                check=False,
            )
            return result.returncode
        finally:
            env.pop("PGPASSWORD", None)
            env.pop("AGENTOS_TEST_POSTGRES_URL", None)
            if (Path(data) / "postmaster.pid").exists():
                run("pg_ctl", "-D", data, "-w", "-t", "20", "-m", "fast", "stop")


if __name__ == "__main__":
    raise SystemExit(main())
