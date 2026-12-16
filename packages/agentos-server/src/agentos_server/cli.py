"""Local bootstrap, schema migration and loopback server launcher."""

import argparse
import asyncio
import hashlib
import json
import os
import socket
import sqlite3
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

import uvicorn
from alembic.util.exc import CommandError
from sqlalchemy.exc import SQLAlchemyError

from agentos_server.api import create_app
from agentos_server.auth import RESOURCE_PATTERN, AuthError, HostedIdentityConfig, JwtAuthenticator
from agentos_server.backup import backup_profile_database, restore_profile_database
from agentos_server.broker import ToolRegistry
from agentos_server.database import (
    enable_sqlite_wal,
    local_storage_ready,
    migrate,
    postgres_engine,
    schema_head,
    schema_ready,
    sqlite_engine,
    storage,
    verify_sqlite_version,
)
from agentos_server.demo import run_demo
from agentos_server.diagnostics import emit
from agentos_server.mcp_server import serve_stdio
from agentos_server.profile import LOCAL_BIND, LOCAL_WORKSPACE, LocalProfile, LocalProfileError
from agentos_server.providers.config import load_config

FAILURE = 5


def _profile_options(parser: argparse.ArgumentParser, *, output: bool = True) -> None:
    parser.add_argument("--profile", choices=("local", "hosted"), default="local")
    parser.add_argument("--data-dir", type=Path, help="Profile directory (default ~/.agentos)")
    if output:
        parser.add_argument("--json", action="store_true", help="Write a JSON result to stdout")


def _parse(argv: Sequence[str] | None, prog: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=prog, description="AgentOS runtime")
    parser.add_argument("--version", action="version", version=version("agentos-server"))
    commands = parser.add_subparsers(dest="command", required=True)
    _profile_options(commands.add_parser("init", help="Initialize and migrate a local profile"))
    doctor = commands.add_parser("doctor", help="Check local credentials and storage")
    _profile_options(doctor)
    doctor.add_argument(
        "--gateway",
        action="store_true",
        help="Also validate private gateway.json offline without contacting providers",
    )
    _profile_options(commands.add_parser("demo", help="Run the packaged offline fixture"))
    db = commands.add_parser("db", help="Manage database migrations and SQLite backups")
    db_commands = db.add_subparsers(dest="db_command", required=True)
    upgrade = db_commands.add_parser("migrate", help="Upgrade to the packaged schema head")
    _profile_options(upgrade)
    upgrade.add_argument("--workspace-id", help="Provision this workspace if absent (hosted only)")
    backup_cmd = db_commands.add_parser("backup", help="Create a verified SQLite backup")
    _profile_options(backup_cmd)
    backup_cmd.add_argument("--output", type=Path, required=True, help="Backup file destination")
    restore_cmd = db_commands.add_parser("restore", help="Restore a SHA-256 verified backup")
    _profile_options(restore_cmd)
    restore_cmd.add_argument("--input", type=Path, required=True, help="Backup file source")
    restore_cmd.add_argument("--sha256", required=True, help="Expected SHA-256 hex digest")
    serve = commands.add_parser("serve", help="Start the local API on loopback")
    _profile_options(serve, output=False)
    serve.add_argument(
        "--disable-fixture-tools", action="store_true", help="Deny fixture tool dispatch"
    )
    serve.add_argument(
        "--enable-plugins",
        action="store_true",
        help="Load approved local tools from private plugins.json",
    )
    serve.add_argument(
        "--enable-mcp",
        action="store_true",
        help="Connect approved MCP tool servers from private mcp.json",
    )
    serve.add_argument(
        "--enable-mcp-server",
        action="store_true",
        help="Expose authenticated read-only Streamable HTTP MCP server at /mcp",
    )
    serve.add_argument(
        "--enable-artifacts",
        action="store_true",
        help="Enable approval-gated workspace artifact publication tool",
    )
    serve.add_argument(
        "--enable-ui",
        action="store_true",
        help="Serve the opt-in local web dashboard and visual DAG editor at /ui",
    )
    serve.add_argument(
        "--hosted-config",
        type=Path,
        help="Hosted JWT identity JSON file (required when --profile hosted)",
    )
    serve.add_argument("--qdrant-port", type=int, help="Use a dedicated loopback Qdrant service")
    serve.add_argument(
        "--enable-gateway",
        action="store_true",
        help="Enable operator routes from private gateway.json",
    )
    serve.add_argument("--host", default=LOCAL_BIND, help="Local bind must be 127.0.0.1")
    serve.add_argument("--port", type=int, default=8765, help="Local API port (0 chooses a port)")
    mcp_serve = commands.add_parser("mcp-serve", help="Run a local stdio MCP server")
    _profile_options(mcp_serve, output=False)
    args = parser.parse_args(argv)
    if args.command == "db" and args.db_command == "migrate":
        if args.profile == "hosted" and (
            args.data_dir is not None or not RESOURCE_PATTERN.fullmatch(args.workspace_id or "")
        ):
            parser.error("Hosted migration requires a valid --workspace-id and no --data-dir.")
        if args.profile == "local" and args.workspace_id is not None:
            parser.error("--workspace-id is for hosted migration only.")
    elif args.profile == "hosted":
        if args.command != "serve" or args.hosted_config is None:
            parser.error("Hosted profile requires hosted identity and deployment verification.")
        if not args.port:
            parser.error("Hosted mode requires a fixed port matching the allowed Host header.")
        if (
            args.enable_ui
            or args.enable_mcp
            or args.enable_mcp_server
            or args.enable_plugins
            or args.enable_gateway
            or args.data_dir is not None
        ):
            parser.error("Local profile options cannot be used with hosted mode.")
    elif args.command == "serve" and args.hosted_config is not None:
        parser.error("--hosted-config requires --profile hosted.")
    if (
        args.command == "serve"
        and args.profile == "local"
        and (args.host != LOCAL_BIND or not (0 <= args.port <= 65535))
    ):
        parser.error("Use --host 127.0.0.1 and a --port from 0 to 65535 for the local profile.")
    if args.command == "serve" and not (0 <= args.port <= 65535):
        parser.error("Use a --port from 0 to 65535.")
    if (
        args.command == "serve"
        and args.qdrant_port is not None
        and not 1 <= args.qdrant_port <= 65535
    ):
        parser.error("Set --qdrant-port between 1 and 65535")
    return args


def _show(status: str, json_output: bool) -> None:
    if json_output:
        print(json.dumps({"profile": "local", "status": status, "sqlite": sqlite3.sqlite_version}))
    else:
        print(f"Local profile {status.replace('_', ' ')} (SQLite {sqlite3.sqlite_version}).")
        if status == "init_required":
            print("Run agentos init with the same --data-dir, then run agentos demo.")


async def _upgrade(profile: LocalProfile) -> None:
    async with storage(sqlite_engine(profile.database)) as engine:
        await migrate(engine, create_local_workspace=True)


async def _check_storage(profile: LocalProfile) -> bool:
    async with storage(sqlite_engine(profile.database)) as engine, engine.connect() as connection:
        return await local_storage_ready(connection)


def _require_storage(profile: LocalProfile) -> None:
    profile.check_database_files()
    if not asyncio.run(_check_storage(profile)):
        raise LocalProfileError("Schema or workspace is unready. Run agentos db migrate.")


def _doctor(profile: LocalProfile, json_output: bool, *, gateway: bool = False) -> int:
    if not profile.directory.exists():
        _show("init_required", json_output)
        return FAILURE if gateway else 0
    profile.ensure_directory()
    profile.read_token()
    _require_storage(profile)
    if gateway:
        config = load_config(profile)
        local = sum(provider.local for provider in config.providers.values())
        summary = {
            "routes": len(config.routes),
            "providers": len(config.providers),
            "local_providers": local,
            "cost_capped": config.max_cost_nanos is not None,
        }
        if json_output:
            print(
                json.dumps(
                    {
                        "profile": "local",
                        "status": "ready",
                        "sqlite": sqlite3.sqlite_version,
                        "gateway": summary,
                    }
                )
            )
        else:
            print(
                f"Gateway configuration valid. {len(config.routes)} routes, "
                f"{local} local providers. No provider contacted."
            )
            print("Start agentos serve --enable-gateway, then run agentos models discover.")
    else:
        _show("ready", json_output)
    return 0


@contextmanager
def _bind_loopback(port: int) -> Iterator[socket.socket]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((LOCAL_BIND, port))
        except OSError:
            raise LocalProfileError(
                f"Could not bind to 127.0.0.1:{port}. Check port availability or use "
                "agentos serve --port 0 to select a free port."
            ) from None
        yield listener


def _local_server(
    profile: LocalProfile,
    port: int,
    token: bytes,
    *,
    enable_gateway: bool = False,
    qdrant_port: int | None = None,
    disable_fixture_tools: bool = False,
    enable_plugins: bool = False,
    enable_mcp: bool = False,
    enable_mcp_server: bool = False,
    enable_artifacts: bool = False,
    enable_ui: bool = False,
) -> uvicorn.Server:
    return uvicorn.Server(
        uvicorn.Config(
            create_app(
                profile,
                port,
                hashlib.sha256(token).digest(),
                load_config(profile) if enable_gateway else None,
                qdrant_port,
                disable_fixture_tools,
                enable_plugins,
                enable_mcp,
                enable_mcp_server,
                enable_artifacts,
                enable_ui,
            ),
            host=LOCAL_BIND,
            port=port,
            proxy_headers=False,
            access_log=False,
            log_config=None,
            log_level="critical",
            timeout_graceful_shutdown=5,
            limit_concurrency=64,
            timeout_keep_alive=5,
            ws="none",
        )
    )


def _serve(
    profile: LocalProfile,
    port: int,
    enable_gateway: bool,
    qdrant_port: int | None,
    disable_fixture_tools: bool,
    enable_plugins: bool,
    enable_mcp: bool,
    enable_mcp_server: bool,
    enable_artifacts: bool,
    enable_ui: bool,
) -> int:
    _require_storage(profile)
    with _bind_loopback(port) as listener:
        actual_port = listener.getsockname()[1]
        server = _local_server(
            profile,
            actual_port,
            profile.read_token(),
            enable_gateway=enable_gateway,
            qdrant_port=qdrant_port,
            disable_fixture_tools=disable_fixture_tools,
            enable_plugins=enable_plugins,
            enable_mcp=enable_mcp,
            enable_mcp_server=enable_mcp_server,
            enable_artifacts=enable_artifacts,
            enable_ui=enable_ui,
        )
        emit("server_starting", port=actual_port)
        server.run(sockets=[listener])
    if not server.started:
        raise LocalProfileError("The local API failed to start.")
    return 0


def _mcp_serve(profile: LocalProfile) -> int:
    _require_storage(profile)

    async def run() -> None:
        async with storage(sqlite_engine(profile.database)) as engine:
            await serve_stdio(engine, ToolRegistry(), LOCAL_WORKSPACE, "local-owner")

    asyncio.run(run())
    return 0


def _demo(profile: LocalProfile, json_output: bool) -> int:
    _require_storage(profile)
    token = profile.read_token()
    with _bind_loopback(0) as listener:
        server = _local_server(profile, listener.getsockname()[1], token)
        run, events = asyncio.run(run_demo(server, listener, token))
    if json_output:
        print(
            json.dumps(
                {
                    "run": run.model_dump(mode="json"),
                    "events": [event.model_dump(mode="json") for event in events],
                }
            )
        )
    else:
        print(f"Fixture run {run.id} {run.status}.")
        if run.result is not None:
            for finding in run.result.findings:
                state = "present" if finding.present else "missing"
                print(f"{finding.agent_id} | {finding.term} | {state}")
            print(f"Model calls {run.result.model_calls}, cost USD {run.result.cost_usd}.")
    return 0


def _hosted_dsn() -> str:
    dsn = os.environ.get("AGENTOS_DATABASE_URL", "")
    if not dsn.startswith("postgresql+asyncpg://"):
        raise LocalProfileError(
            "Hosted mode requires AGENTOS_DATABASE_URL set to a postgresql+asyncpg:// DSN."
        )
    return dsn


async def _migrate_hosted(args: argparse.Namespace) -> int:
    async with storage(postgres_engine(_hosted_dsn())) as engine:
        await migrate(engine, hosted_workspace=args.workspace_id)
    result = {
        "profile": "hosted",
        "status": "ready",
        "schema": schema_head(),
        "workspace_id": args.workspace_id,
    }
    print(json.dumps(result) if args.json else f"Hosted workspace ready at schema {schema_head()}.")
    return 0


def _serve_hosted(args: argparse.Namespace) -> int:
    dsn = _hosted_dsn()
    try:
        hosted_cfg = HostedIdentityConfig.model_validate_json(Path(args.hosted_config).read_bytes())
        JwtAuthenticator(hosted_cfg).check_configuration()
    except (OSError, ValueError, AuthError):
        raise LocalProfileError(
            "Check hosted identity configuration and verification key."
        ) from None

    async def verify_pg() -> bool:
        async with storage(postgres_engine(dsn)) as eng, eng.connect() as conn:
            return await schema_ready(conn)

    if not asyncio.run(verify_pg()):
        raise LocalProfileError("Hosted PostgreSQL schema is not at packaged head.")
    pg_eng = postgres_engine(dsn)
    app = create_app(
        None,
        args.port,
        hashlib.sha256(b"hosted-jwt-only").digest(),
        qdrant_port=args.qdrant_port,
        disable_fixture_tools=args.disable_fixture_tools,
        enable_artifacts=args.enable_artifacts,
        enable_ui=args.enable_ui,
        hosted_auth=hosted_cfg,
        engine_override=pg_eng,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=args.host,
            port=args.port,
            proxy_headers=False,
            access_log=False,
            log_config=None,
            log_level="critical",
            timeout_graceful_shutdown=5,
            limit_concurrency=128,
            timeout_keep_alive=5,
            ws="none",
        )
    )
    emit("server_starting", port=args.port)
    server.run()
    if not server.started:
        raise LocalProfileError("The hosted API failed to start.")
    return 0


def main(argv: Sequence[str] | None = None, *, prog: str = "agentos-server") -> int:
    args = _parse(argv, prog)
    try:
        if args.profile == "hosted":
            try:
                if args.command == "db":
                    return asyncio.run(_migrate_hosted(args))
                return _serve_hosted(args)
            except LocalProfileError:
                raise
            except Exception:
                # Driver and URL parser errors can contain credentials.
                raise LocalProfileError(
                    "Hosted startup failed. Check PostgreSQL connectivity, permissions and schema."
                ) from None
        verify_sqlite_version()
        profile = LocalProfile.resolve(args.data_dir)
        if args.command == "doctor":
            return _doctor(profile, args.json, gateway=args.gateway)
        profile.ensure_directory(create=args.command in {"init", "db"})
        with profile.exclusive():
            if args.command == "serve":
                return _serve(
                    profile,
                    args.port,
                    args.enable_gateway,
                    args.qdrant_port,
                    args.disable_fixture_tools,
                    args.enable_plugins,
                    args.enable_mcp,
                    args.enable_mcp_server,
                    args.enable_artifacts,
                    args.enable_ui,
                )
            if args.command == "mcp-serve":
                return _mcp_serve(profile)
            if args.command == "db" and args.db_command == "backup":
                _require_storage(profile)
                dest, digest_hex, size = backup_profile_database(profile, args.output)
                if args.json:
                    print(
                        json.dumps(
                            {
                                "status": "backed_up",
                                "path": str(dest),
                                "sha256": digest_hex,
                                "size_bytes": size,
                            }
                        )
                    )
                else:
                    print(f"Backed up database to {dest} ({size} bytes, sha256={digest_hex}).")
                return 0
            if args.command == "db" and args.db_command == "restore":
                restored_sha = restore_profile_database(profile, args.input, args.sha256)
                if not asyncio.run(_check_storage(profile)):
                    raise LocalProfileError("Restored database failed readiness verification.")
                if args.json:
                    print(json.dumps({"status": "restored", "sha256": restored_sha}))
                else:
                    print(f"Restored database (sha256={restored_sha}).")
                return 0
            if args.command == "demo":
                return _demo(profile, args.json)
            profile.provision_token()
            profile.create_database_file()
            enable_sqlite_wal(profile.database)
            asyncio.run(_upgrade(profile))
            if args.json:
                print(json.dumps({"profile": "local", "status": "ready", "schema": schema_head()}))
            else:
                print(f"Local profile ready at schema {schema_head()}.")
        return 0
    except KeyboardInterrupt:
        return 130
    except LocalProfileError as error:
        print(str(error), file=sys.stderr)
    except FileNotFoundError:
        print("Profile files are missing. Run agentos init with the same options.", file=sys.stderr)
    except (OSError, SQLAlchemyError, CommandError, sqlite3.Error):
        print(
            "Local storage operation failed. Check profile permissions, free space, "
            "and schema compatibility.",
            file=sys.stderr,
        )
    return FAILURE
