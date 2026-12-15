"""Dispatch local commands through the installed matching runtime."""

import argparse
import sys
from collections.abc import Callable, Sequence
from importlib.metadata import PackageNotFoundError, distribution, version
from typing import cast

FAILURE = 5
COMMANDS = {"init", "doctor", "db", "serve", "demo", "mcp-serve"}


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in COMMANDS:
        parser = argparse.ArgumentParser(prog="agentos", description="AgentOS command line")
        parser.add_argument("--version", action="version", version=version("agentos-client"))
        parser.epilog = "Local commands: init, doctor, db migrate, serve, demo, mcp-serve."
        if args:
            parser.parse_args(args)
        else:
            parser.print_help()
        return 0

    client_version = version("agentos-client")
    try:
        runtime = distribution("agentos-server")
    except PackageNotFoundError:
        runtime = None
    if runtime is None or runtime.version != client_version:
        print(
            f"Local commands require agentos-server=={client_version} in the same environment. "
            "In a source checkout, run uv sync --locked --all-packages.",
            file=sys.stderr,
        )
        return FAILURE
    entry = runtime.entry_points.select(group="agentos.runtime", name="local")
    if len(entry) != 1:
        print("The installed AgentOS runtime entry point is unavailable.", file=sys.stderr)
        return FAILURE
    command = cast(Callable[..., int], next(iter(entry)).load())
    return command(args, prog="agentos")
