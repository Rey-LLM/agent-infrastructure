"""Dispatch local commands through the runtime and remote API commands through AgentOSClient."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from importlib.metadata import PackageNotFoundError, distribution, version
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel

from agentos.client import AgentOSClient, AgentOSError
from agentos.memory import MemoryQuery, MemoryWrite
from agentos.observability import EvalSuiteRequest
from agentos.recovery import ScheduleCreate

FAILURE = 5
LOCAL_COMMANDS = {"init", "doctor", "db", "serve", "demo", "mcp-serve"}


def _add_conn_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--url", default="http://127.0.0.1:8765", help="AgentOS API base URL")
    parser.add_argument("--data-dir", type=Path, help="Local profile directory for token lookup")
    parser.add_argument("--token", help="Explicit bearer token")


def _client_from_args(args: argparse.Namespace) -> AgentOSClient:
    token: str | None = args.token
    if token is None:
        directory = Path.home() / ".agentos" if args.data_dir is None else args.data_dir
        token_path = directory / "local.token"
        if token_path.is_file():
            token = token_path.read_text(encoding="ascii").strip()
    return AgentOSClient(args.url, token=token)


def _dump(obj: Any) -> None:
    if isinstance(obj, BaseModel):
        print(obj.model_dump_json(indent=2))
    elif isinstance(obj, list):
        print(
            json.dumps(
                [
                    item.model_dump(mode="json") if isinstance(item, BaseModel) else item
                    for item in obj
                ],
                indent=2,
            )
        )
    else:
        print(json.dumps(obj, indent=2))


def _build_remote_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentos", description="AgentOS command line")
    parser.add_argument("--version", action="version", version=version("agentos-client"))
    parser.epilog = (
        "Local commands: init, doctor, db migrate, serve, demo, mcp-serve. "
        "API commands: workflows, runs, tools, approvals, artifacts, memory, "
        "evals, traces, metrics, schedules."
    )
    sub = parser.add_subparsers(dest="group")

    wf = sub.add_parser("workflows", help="Validate, publish, and inspect workflows")
    wf_sub = wf.add_subparsers(dest="action", required=True)
    for name in ("validate", "publish"):
        p = wf_sub.add_parser(name)
        _add_conn_args(p)
        p.add_argument("workflow_id")
        p.add_argument("file", type=Path)
        p.add_argument("--yaml", action="store_true")
    wf_get = wf_sub.add_parser("get")
    _add_conn_args(wf_get)
    wf_get.add_argument("workflow_id")
    wf_get.add_argument("revision")

    runs = sub.add_parser("runs", help="Submit, inspect, cancel, and replay workflow runs")
    runs_sub = runs.add_subparsers(dest="action", required=True)
    r_sub = runs_sub.add_parser("submit")
    _add_conn_args(r_sub)
    r_sub.add_argument("workflow_id")
    r_sub.add_argument("revision")
    r_sub.add_argument("--idempotency-key")
    r_sub.add_argument("--wait", action="store_true")
    for name in ("get", "events", "steps", "tools", "cancel", "checkpoints", "replay"):
        p = runs_sub.add_parser(name)
        _add_conn_args(p)
        p.add_argument("run_id")
    r_fork = runs_sub.add_parser("fork")
    _add_conn_args(r_fork)
    r_fork.add_argument("checkpoint_id")
    r_fork.add_argument("--idempotency-key")

    tools = sub.add_parser("tools", help="Inspect tool catalog")
    tools_sub = tools.add_subparsers(dest="action", required=True)
    _add_conn_args(tools_sub.add_parser("list"))

    appr = sub.add_parser("approvals", help="Inspect and decide durable approvals")
    appr_sub = appr.add_subparsers(dest="action", required=True)
    a_list = appr_sub.add_parser("list")
    _add_conn_args(a_list)
    a_list.add_argument(
        "--status", choices=("pending", "approved", "denied", "expired", "cancelled")
    )
    for name in ("approve", "deny"):
        p = appr_sub.add_parser(name)
        _add_conn_args(p)
        p.add_argument("approval_id")
        p.add_argument("--reason")

    art = sub.add_parser("artifacts", help="Inspect published workspace artifacts")
    art_sub = art.add_subparsers(dest="action", required=True)
    art_list = art_sub.add_parser("list")
    _add_conn_args(art_list)
    art_list.add_argument("--run-id")
    art_get = art_sub.add_parser("get")
    _add_conn_args(art_get)
    art_get.add_argument("artifact_id")

    mem = sub.add_parser("memory", help="Store and search private memory")
    mem_sub = mem.add_subparsers(dest="action", required=True)
    m_add = mem_sub.add_parser("add")
    _add_conn_args(m_add)
    m_add.add_argument("content")
    m_add.add_argument("--source", default="cli")
    m_search = mem_sub.add_parser("search")
    _add_conn_args(m_search)
    m_search.add_argument("query")
    m_search.add_argument("--limit", type=int, default=5)

    ev = sub.add_parser("evals", help="Run and compare workflow evaluations")
    ev_sub = ev.add_subparsers(dest="action", required=True)
    e_run = ev_sub.add_parser("run")
    _add_conn_args(e_run)
    e_run.add_argument("file", type=Path)
    _add_conn_args(ev_sub.add_parser("list"))
    e_cmp = ev_sub.add_parser("compare")
    _add_conn_args(e_cmp)
    e_cmp.add_argument("baseline")
    e_cmp.add_argument("candidate")

    tr = sub.add_parser("traces", help="Inspect structured traces and export OTLP")
    tr_sub = tr.add_subparsers(dest="action", required=True)
    t_list = tr_sub.add_parser("list")
    _add_conn_args(t_list)
    t_list.add_argument("--run-id")
    t_list.add_argument("--trace-id")
    t_otlp = tr_sub.add_parser("otlp")
    _add_conn_args(t_otlp)
    t_otlp.add_argument("trace_id")

    met = sub.add_parser("metrics", help="Inspect workspace analytics metrics")
    _add_conn_args(met)

    sch = sub.add_parser("schedules", help="Manage recurring workflow schedules")
    sch_sub = sch.add_subparsers(dest="action", required=True)
    s_new = sch_sub.add_parser("create")
    _add_conn_args(s_new)
    s_new.add_argument("name")
    s_new.add_argument("workflow_id")
    s_new.add_argument("revision")
    s_new.add_argument("--interval", type=int, required=True)
    s_new.add_argument("--max-runs", type=int)
    _add_conn_args(sch_sub.add_parser("list"))
    for name in ("pause", "resume", "cancel"):
        p = sch_sub.add_parser(name)
        _add_conn_args(p)
        p.add_argument("schedule_id")

    return parser


def _dispatch_remote(args: argparse.Namespace) -> int:
    client = _client_from_args(args)
    group = args.group
    if group == "metrics":
        _dump(client.get_metrics())
        return 0
    action = args.action
    if group == "workflows":
        if action in {"validate", "publish"}:
            raw = args.file.read_text(encoding="utf-8")
            is_yaml = args.yaml or args.file.suffix.lower() in {".yaml", ".yml"}
            fn = client.validate_workflow if action == "validate" else client.publish_workflow
            _dump(fn(args.workflow_id, raw, yaml=is_yaml))
        else:
            _dump(client.get_workflow(args.workflow_id, args.revision))
    elif group == "runs":
        if action == "submit":
            run = client.submit_run(
                args.workflow_id, args.revision, idempotency_key=args.idempotency_key
            )
            if args.wait:
                run = client.wait_for_run(run.id)
            _dump(run)
        elif action == "get":
            _dump(client.get_run(args.run_id))
        elif action == "events":
            _dump(client.get_run_events(args.run_id))
        elif action == "steps":
            _dump(client.get_run_steps(args.run_id))
        elif action == "tools":
            _dump(client.get_run_tools(args.run_id))
        elif action == "cancel":
            _dump(client.cancel_run(args.run_id))
        elif action == "checkpoints":
            _dump(client.list_checkpoints(args.run_id))
        elif action == "replay":
            _dump(client.replay_run(args.run_id))
        elif action == "fork":
            _dump(client.fork_checkpoint(args.checkpoint_id, idempotency_key=args.idempotency_key))
    elif group == "tools":
        _dump(client.list_tools())
    elif group == "approvals":
        if action == "list":
            _dump(client.list_approvals(args.status))
        else:
            _dump(client.decide_approval(args.approval_id, action, reason=args.reason))
    elif group == "artifacts":
        if action == "list":
            _dump(client.list_artifacts(args.run_id))
        else:
            _dump(client.get_artifact(args.artifact_id))
    elif group == "memory":
        if action == "add":
            _dump(client.create_memory(MemoryWrite(content=args.content, source=args.source)))
        else:
            _dump(client.search_memory(MemoryQuery(query=args.query, limit=args.limit)))
    elif group == "evals":
        if action == "run":
            suite = EvalSuiteRequest.model_validate_json(args.file.read_bytes())
            _dump(client.run_eval_suite(suite))
        elif action == "list":
            _dump(client.list_eval_runs())
        else:
            _dump(client.compare_evals(args.baseline, args.candidate))
    elif group == "traces":
        if action == "list":
            _dump(client.list_traces(run_id=args.run_id, trace_id=args.trace_id))
        else:
            _dump(client.export_otlp(args.trace_id))
    elif group == "schedules":
        if action == "create":
            _dump(
                client.create_schedule(
                    ScheduleCreate(
                        name=args.name,
                        workflow_id=args.workflow_id,
                        revision=args.revision,
                        interval_seconds=args.interval,
                        max_runs=args.max_runs,
                    )
                )
            )
        elif action == "list":
            _dump(client.list_schedules())
        elif action == "pause":
            _dump(client.pause_schedule(args.schedule_id))
        elif action == "resume":
            _dump(client.resume_schedule(args.schedule_id))
        elif action == "cancel":
            _dump(client.cancel_schedule(args.schedule_id))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in LOCAL_COMMANDS:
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

    parser = _build_remote_parser()
    if not args:
        parser.print_help()
        return 0
    parsed = parser.parse_args(args)
    try:
        return _dispatch_remote(parsed)
    except (AgentOSError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return FAILURE
