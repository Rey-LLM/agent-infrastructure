"""Dispatch local commands through the runtime and remote API commands through AgentOSClient."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from importlib.metadata import PackageNotFoundError, distribution, version
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from agentos.client import AgentOSClient, AgentOSError
from agentos.memory import MemoryQuery, MemoryWrite, StatePatch
from agentos.models import ModelRequest, TokenEstimateRequest
from agentos.observability import EvalSuiteRequest
from agentos.recovery import ScheduleCreate
from agentos.security import SandboxCheckRequest
from agentos.workflows import PortableWorkflowBundle

FAILURE = 5
LOCAL_COMMANDS = {"init", "doctor", "db", "serve", "demo", "mcp-serve"}


def _add_conn_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--url", default="http://127.0.0.1:8765", help="AgentOS API base URL")
    credentials = parser.add_mutually_exclusive_group()
    credentials.add_argument("--data-dir", type=Path, help="Local token directory (127.0.0.1 only)")
    credentials.add_argument(
        "--token-stdin", action="store_true", help="Read a bearer token from standard input"
    )
    credentials.add_argument(
        "--token", help="Explicit token, visible in process listings. Prefer --token-stdin."
    )


def _client_from_args(args: argparse.Namespace) -> AgentOSClient:
    token: str | None = args.token
    parts = urlsplit(args.url)
    local = (
        parts.scheme == "http"
        and parts.hostname == "127.0.0.1"
        and parts.path in {"", "/"}
        and not parts.query
        and not parts.fragment
        and parts.username is None
        and parts.password is None
    )
    if args.token_stdin:
        token = sys.stdin.readline(4098).strip()
        if not token or len(token) > 4096:
            raise ValueError("Supply one bearer token on standard input.")
    elif token is None and not local:
        raise ValueError(
            "Local token lookup is limited to http://127.0.0.1. Use --token-stdin for hosted."
        )
    elif token is None:
        directory = Path.home() / ".agentos" if args.data_dir is None else args.data_dir
        token_path = directory / "local.token"
        if not token_path.is_file():
            raise ValueError(
                "Local token missing. Run agentos init or select the correct --data-dir."
            )
        token = token_path.read_text(encoding="ascii").strip()
        if not token:
            raise ValueError("Local token file is empty.")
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
    parser = argparse.ArgumentParser(
        prog="agentos",
        description="Run and inspect durable AgentOS workflows",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=version("agentos-client"))
    parser.epilog = (
        "First local run (requires the matching agentos-server)\n"
        "  agentos init\n"
        "  agentos doctor\n"
        "  agentos demo --json\n"
        "  agentos doctor --gateway  (optional, after configuring gateway.json)\n"
        "  agentos serve --enable-ui\n\n"
        "Use the same --data-dir for each command if you change the profile.\n"
        "Use agentos db --help for migrations and backups or agentos mcp-serve --help for stdio.\n"
        "With the server running, try agentos runs list. Hosted APIs require --token-stdin\n"
        "or an explicit token. Use HTTPS for remote connections."
    )
    sub = parser.add_subparsers(dest="group")

    wf = sub.add_parser(
        "workflows", help="List, validate, publish, inspect, export, and import workflows"
    )
    wf_sub = wf.add_subparsers(dest="action", required=True)
    wf_list = wf_sub.add_parser("list")
    _add_conn_args(wf_list)
    wf_list.add_argument("--limit", type=int, default=100)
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
    wf_exp = wf_sub.add_parser("export")
    _add_conn_args(wf_exp)
    wf_exp.add_argument("workflow_id")
    wf_exp.add_argument("revision")
    wf_imp = wf_sub.add_parser("import")
    _add_conn_args(wf_imp)
    wf_imp.add_argument("file", type=Path)

    tpl = sub.add_parser("templates", help="List curated reusable workflow templates")
    tpl_sub = tpl.add_subparsers(dest="action", required=True)
    _add_conn_args(tpl_sub.add_parser("list"))

    runs = sub.add_parser(
        "runs",
        help="List, submit, inspect, diagnose, export flight recorder, cancel, and replay runs",
    )
    runs_sub = runs.add_subparsers(dest="action", required=True)
    r_list = runs_sub.add_parser("list")
    _add_conn_args(r_list)
    r_list.add_argument("--limit", type=int, default=50)
    r_sub = runs_sub.add_parser("submit")
    _add_conn_args(r_sub)
    r_sub.add_argument("workflow_id")
    r_sub.add_argument("revision")
    r_sub.add_argument("--idempotency-key")
    r_sub.add_argument("--wait", action="store_true")
    for name in (
        "get",
        "events",
        "steps",
        "tools",
        "cancel",
        "checkpoints",
        "replay",
        "diagnose",
        "flight-recorder",
    ):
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

    mcp_p = sub.add_parser("mcp", help="Inspect approved MCP client servers")
    mcp_sub = mcp_p.add_subparsers(dest="action", required=True)
    _add_conn_args(mcp_sub.add_parser("list"))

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

    mem = sub.add_parser("memory", help="List, store, search, delete, and index private memory")
    mem_sub = mem.add_subparsers(dest="action", required=True)
    m_list = mem_sub.add_parser("list")
    _add_conn_args(m_list)
    m_list.add_argument("--limit", type=int, default=100)
    m_add = mem_sub.add_parser("add")
    _add_conn_args(m_add)
    m_add.add_argument("content")
    m_add.add_argument("--source", default="cli")
    m_add.add_argument("--ttl", type=int)
    m_add.add_argument("--indexable", action="store_true")
    m_search = mem_sub.add_parser("search")
    _add_conn_args(m_search)
    m_search.add_argument("query")
    m_search.add_argument("--mode", choices=("lexical", "vector"), default="lexical")
    m_search.add_argument("--limit", type=int, default=5)
    m_del = mem_sub.add_parser("delete")
    _add_conn_args(m_del)
    m_del.add_argument("item_id")
    m_del.add_argument("--revision", type=int, required=True)
    _add_conn_args(mem_sub.add_parser("index-status"))
    _add_conn_args(mem_sub.add_parser("rebuild"))

    st = sub.add_parser("state", help="Inspect and patch optimistic session state")
    st_sub = st.add_subparsers(dest="action", required=True)
    for name in ("get", "history"):
        p = st_sub.add_parser(name)
        _add_conn_args(p)
        p.add_argument("session_id")
    st_patch = st_sub.add_parser("patch")
    _add_conn_args(st_patch)
    st_patch.add_argument("session_id")
    st_patch.add_argument("--expected-revision", type=int, required=True)
    st_patch.add_argument("--topic")
    st_patch.add_argument("--summary")
    st_patch.add_argument("--cursor")
    st_patch.add_argument("--label")
    st_patch.add_argument("--merge-disjoint", action="store_true")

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

    sch = sub.add_parser("schedules", help="Manage interval and cron workflow schedules")
    sch_sub = sch.add_subparsers(dest="action", required=True)
    s_new = sch_sub.add_parser("create")
    _add_conn_args(s_new)
    s_new.add_argument("name")
    s_new.add_argument("workflow_id")
    s_new.add_argument("revision")
    s_new.add_argument("--interval", type=int)
    s_new.add_argument("--cron")
    s_new.add_argument("--max-runs", type=int)
    _add_conn_args(sch_sub.add_parser("list"))
    for name in ("pause", "resume", "cancel", "trigger"):
        p = sch_sub.add_parser(name)
        _add_conn_args(p)
        p.add_argument("schedule_id")

    sb = sub.add_parser("sandbox", help="Inspect fail-closed sandbox status and dry-run policy")
    sb_sub = sb.add_subparsers(dest="action", required=True)
    _add_conn_args(sb_sub.add_parser("status"))
    _add_conn_args(sb_sub.add_parser("policy"))
    sb_chk = sb_sub.add_parser("check")
    _add_conn_args(sb_chk)
    sb_chk.add_argument("command")
    sb_chk.add_argument("--arg", action="append", default=[])
    sb_chk.add_argument("--timeout", type=int, default=5)
    sb_chk.add_argument("--network", action="store_true")

    mod = sub.add_parser(
        "models", help="Inspect Model Gateway routes, routing, discovery, health, and analytics"
    )
    mod_sub = mod.add_subparsers(dest="action", required=True)
    _add_conn_args(mod_sub.add_parser("routes"))
    _add_conn_args(mod_sub.add_parser("budget"))
    _add_conn_args(mod_sub.add_parser("health"))
    discover = mod_sub.add_parser("discover", help="Probe loopback model catalogs")
    _add_conn_args(discover)
    discover.add_argument(
        "--require-local",
        action="store_true",
        help="Exit nonzero unless at least one configured local model is listed",
    )
    _add_conn_args(mod_sub.add_parser("analytics"))
    _add_conn_args(mod_sub.add_parser("presets"))
    mod_u = mod_sub.add_parser("usage")
    _add_conn_args(mod_u)
    mod_u.add_argument("request_id")
    mod_ex = mod_sub.add_parser("explain")
    _add_conn_args(mod_ex)
    mod_ex.add_argument("route")
    mod_ex.add_argument("--prompt", default="Explain routing policy selection.")
    mod_ex.add_argument("--classification", choices=("local", "public"), default="local")
    mod_ex.add_argument(
        "--mode",
        choices=("configured", "free_only", "local_only", "budget_controlled", "quality_first"),
    )
    mod_ex.add_argument("--max-output-tokens", type=int, default=256)
    mod_ex.add_argument("--max-cost-nanos", type=int)
    mod_est = mod_sub.add_parser("estimate")
    _add_conn_args(mod_est)
    mod_est.add_argument("--prompt", required=True)
    mod_est.add_argument("--max-output-tokens", type=int, default=256)
    mod_est.add_argument("--route")

    return parser


def _dispatch_remote(args: argparse.Namespace) -> int:
    client = _client_from_args(args)
    group = args.group
    if group == "metrics":
        _dump(client.get_metrics())
        return 0
    action = args.action
    if group == "workflows":
        if action == "list":
            _dump(client.list_workflows(limit=args.limit))
        elif action in {"validate", "publish"}:
            raw = args.file.read_text(encoding="utf-8")
            is_yaml = args.yaml or args.file.suffix.lower() in {".yaml", ".yml"}
            fn = client.validate_workflow if action == "validate" else client.publish_workflow
            _dump(fn(args.workflow_id, raw, yaml=is_yaml))
        elif action == "export":
            _dump(client.export_workflow(args.workflow_id, args.revision))
        elif action == "import":
            bundle = PortableWorkflowBundle.model_validate_json(args.file.read_bytes())
            _dump(client.import_workflow(bundle))
        else:
            _dump(client.get_workflow(args.workflow_id, args.revision))
    elif group == "templates":
        _dump(client.list_templates())
    elif group == "runs":
        if action == "list":
            _dump(client.list_runs(limit=args.limit))
        elif action == "submit":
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
        elif action == "diagnose":
            _dump(client.diagnose_run(args.run_id))
        elif action == "flight-recorder":
            _dump(client.export_flight_recorder(args.run_id))
        elif action == "fork":
            _dump(client.fork_checkpoint(args.checkpoint_id, idempotency_key=args.idempotency_key))
    elif group == "tools":
        _dump(client.list_tools())
    elif group == "mcp":
        _dump(client.list_mcp_servers())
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
        if action == "list":
            _dump(client.list_memory(limit=args.limit))
        elif action == "add":
            _dump(
                client.create_memory(
                    MemoryWrite(
                        content=args.content,
                        source=args.source,
                        ttl_seconds=args.ttl,
                        indexable=args.indexable,
                    )
                )
            )
        elif action == "search":
            _dump(
                client.search_memory(
                    MemoryQuery(query=args.query, mode=args.mode, limit=args.limit)
                )
            )
        elif action == "delete":
            client.delete_memory(args.item_id, args.revision)
            _dump({"status": "deleted", "id": args.item_id})
        elif action == "index-status":
            _dump(client.memory_index_status())
        elif action == "rebuild":
            _dump(client.rebuild_memory())
    elif group == "state":
        if action == "get":
            _dump(client.get_state(args.session_id))
        elif action == "history":
            _dump(client.get_state_history(args.session_id))
        elif action == "patch":
            changes: dict[str, str | None] = {}
            for key in ("topic", "summary", "cursor", "label"):
                val = getattr(args, key)
                if val is not None:
                    changes[key] = val
            _dump(
                client.patch_state(
                    args.session_id,
                    StatePatch.model_validate_json(
                        json.dumps(
                            {
                                "expected_revision": args.expected_revision,
                                "changes": changes,
                                "merge_disjoint": args.merge_disjoint,
                            }
                        )
                    ),
                )
            )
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
                        cron=args.cron,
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
        elif action == "trigger":
            _dump(client.trigger_schedule(args.schedule_id))
    elif group == "sandbox":
        if action == "status":
            _dump(client.sandbox_status())
        elif action == "policy":
            _dump(client.sandbox_policy())
        elif action == "check":
            _dump(
                client.sandbox_check(
                    SandboxCheckRequest(
                        command=args.command,
                        args=tuple(args.arg),
                        timeout_seconds=args.timeout,
                        network=args.network,
                    )
                )
            )
    elif group == "models":
        if action == "routes":
            _dump(client.model_routes())
        elif action == "budget":
            _dump(client.model_budget())
        elif action == "health":
            _dump(client.model_health())
        elif action == "discover":
            catalog = client.model_discover()
            _dump(catalog)
            if args.require_local and not any(
                item.local and item.configured_model_available for item in catalog
            ):
                print(
                    "No configured local model found. Start the model server and check "
                    "the model ID and port in gateway.json.",
                    file=sys.stderr,
                )
                return FAILURE
        elif action == "analytics":
            _dump(client.model_analytics())
        elif action == "presets":
            _dump(client.model_presets())
        elif action == "usage":
            _dump(client.model_usage(args.request_id))
        elif action == "explain":
            _dump(
                client.model_explain(
                    ModelRequest(
                        route=args.route,
                        classification=args.classification,
                        prompt=args.prompt,
                        max_output_tokens=args.max_output_tokens,
                        routing_mode=args.mode,
                        max_cost_nanos=args.max_cost_nanos,
                    )
                )
            )
        elif action == "estimate":
            _dump(
                client.estimate_tokens(
                    TokenEstimateRequest(
                        prompt=args.prompt,
                        max_output_tokens=args.max_output_tokens,
                        route=args.route,
                    )
                )
            )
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
    except ValidationError:
        print(
            "Invalid request or response data. Check the schema and field types.", file=sys.stderr
        )
        return FAILURE
    except (AgentOSError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return FAILURE
