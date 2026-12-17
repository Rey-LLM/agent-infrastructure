"""The loopback-only AgentOS HTTP composition root and v1 starter routes."""

import asyncio
import hashlib
import hmac
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from dataclasses import dataclass
from importlib.resources import files
from typing import Annotated, Any, Literal
from uuid import uuid4

from agentos.agents import (
    A2AAgentCard,
    AgentDuplicateRequest,
    AgentRevision,
    AgentSpec,
    AgentSummary,
    AgentTemplateInstantiateRequest,
    AgentTemplateInstantiateResult,
    AgentTemplateView,
    PlaygroundApprovalRequest,
    PlaygroundReport,
    PlaygroundSessionCreate,
    PlaygroundSessionDetail,
    PlaygroundSessionView,
    PlaygroundStreamEvent,
    PlaygroundTurnRequest,
    PlaygroundTurnView,
    PortableAgentBundle,
)
from agentos.arena import ArenaRunRequest, ArenaRunView
from agentos.contracts import Liveness, Problem, Readiness, WorkspaceView
from agentos.memory import (
    IndexStatus,
    MemoryItem,
    MemoryQuery,
    MemoryResults,
    MemoryWrite,
    StatePatch,
    StateRevision,
)
from agentos.models import (
    BudgetSnapshot,
    GatewayAnalytics,
    ModelEvent,
    ModelRequest,
    ModelResult,
    ModelRoute,
    ProviderDiscoveryResult,
    ProviderHealthView,
    ProviderPreset,
    RoutingExplanation,
    TokenEstimateRequest,
    TokenEstimateResult,
    UsageAttempt,
)
from agentos.observability import (
    EvalComparisonView,
    EvalRunView,
    EvalSuiteRequest,
    SpanView,
    WorkspaceMetrics,
)
from agentos.recovery import (
    CheckpointView,
    FlightRecorderBundle,
    ReplayResult,
    RunDiagnosis,
    ScheduleCreate,
    ScheduleView,
)
from agentos.runs import RunEvent, RunRequest, RunView, StepView
from agentos.security import (
    ApprovalDecision,
    ApprovalRequestView,
    ApprovalStatus,
    ArtifactView,
    PolicyDecision,
    SandboxCheckRequest,
    SandboxPolicyView,
    SandboxStatus,
)
from agentos.teams import (
    TeamApprovalDecision,
    TeamRevision,
    TeamRunRequest,
    TeamRunView,
    TeamSpec,
    TeamSummary,
)
from agentos.tools import McpServerSummary, ToolManifest, ToolOperation
from agentos.workflows import (
    PortableWorkflowBundle,
    ResourceId,
    RevisionId,
    WorkflowRevision,
    WorkflowSpec,
    WorkflowSummary,
    WorkflowTemplate,
)
from fastapi import Depends, FastAPI, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import AliasEvent, CollectionEndEvent, CollectionStartEvent
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from agentos_server.agent_studio import (
    AgentRepository,
    AgentRuntime,
    AgentStudioError,
    PlaygroundRepository,
    build_a2a_agent_card,
    canonical_agent_spec,
    compile_agent_workflow_preview,
    export_agent_bundle,
    verify_agent_bundle,
)
from agentos_server.agent_templates import builtin_agent_templates, instantiate_agent_template
from agentos_server.arena import ArenaError, ArenaRepository, ModelArenaService
from agentos_server.auth import AuthError, HostedIdentityConfig, JwtAuthenticator, require_role
from agentos_server.broker import ToolRegistry, inspect_tools
from agentos_server.database import (
    WorkspaceRepository,
    local_storage_ready,
    schema_ready,
    sqlite_engine,
    storage,
)
from agentos_server.diagnostics import emit
from agentos_server.fixture_worker import work_fixtures
from agentos_server.flight_recorder import build_flight_recorder, diagnose_run, estimate_tokens
from agentos_server.guards import contains_secret, frame_untrusted_memory
from agentos_server.mcp_client import activate_mcp, load_mcp_config
from agentos_server.mcp_server import create_streamable_http_manager
from agentos_server.memory import Conflict, MemoryStore, Missing
from agentos_server.observability import (
    EvalRepository,
    ObservabilityError,
    TraceRepository,
    collect_metrics,
)
from agentos_server.plugins import activate
from agentos_server.profile import LOCAL_BIND, LOCAL_WORKSPACE, LocalProfile
from agentos_server.providers.config import GatewayConfig, ProviderError, provider_presets
from agentos_server.providers.gateway import ModelGateway
from agentos_server.providers.ledger import budget_snapshot, gateway_analytics, inspect_usage
from agentos_server.recovery import (
    CheckpointRepository,
    RecoveryError,
    ScheduleRepository,
    replay_run,
    schedule_loop,
)
from agentos_server.run_repository import RunRejected, RunRepository
from agentos_server.sandbox import PolicyEnforcedSandbox, SandboxRequest
from agentos_server.scheduler import RunKey, now_ms
from agentos_server.security import ApprovalError, ApprovalRepository, ArtifactRepository
from agentos_server.teams import (
    TeamError,
    TeamOrchestrator,
    TeamRepository,
    TeamRunRepository,
    canonical_team_spec,
    validate_delegation_graph,
)
from agentos_server.templates import (
    builtin_templates,
    export_workflow_bundle,
    verify_workflow_bundle,
)
from agentos_server.vector import Qdrant, project_loop, retrieve
from agentos_server.workflow import InvalidWorkflow, compile_workflow
from agentos_server.workflow_repository import WorkflowRepository

PROBLEM_MEDIA = "application/problem+json"
AUTH_CHALLENGE = {"WWW-Authenticate": "Bearer"}
bearer_scheme = HTTPBearer(auto_error=False)
BODY_LIMIT = 32 * 1024
RunId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class LocalPrincipal:
    workspace_id: str
    actor_id: str
    role: str = "admin"


def problem(
    request: Request,
    status: int,
    code: str,
    title: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = Problem(
        type=f"urn:agentos:problem:{code}",
        title=title,
        status=status,
        code=code,
        request_id=request.state.request_id,
    )
    return JSONResponse(
        content=body.model_dump(), status_code=status, media_type=PROBLEM_MEDIA, headers=headers
    )


def problem_docs(title: str) -> dict[str, object]:
    return {
        "description": title,
        "content": {PROBLEM_MEDIA: {"schema": Problem.model_json_schema()}},
    }


class Denial(Exception):
    def __init__(self, status: int, code: str, title: str) -> None:
        self.status = status
        self.code = code
        self.title = title


def unique_json_object(items: list[tuple[str, object]]) -> dict[str, object]:
    mapping = dict(items)
    if len(items) != len(mapping):
        raise ValueError("Duplicate JSON key")
    return mapping


async def read_json[Body: BaseModel](request: Request, model: type[Body]) -> Body:
    types = request.headers.getlist("content-type")
    media = types[0].split(";", 1)[0].strip().lower() if len(types) == 1 else ""
    yaml_input = media == "application/yaml" and model is WorkflowSpec
    if media != "application/json" and not yaml_input:
        raise Denial(415, "unsupported_media_type", "Submit requests as application/json")
    body = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(body) + len(chunk) > BODY_LIMIT:
                    raise Denial(413, "body_too_large", "Request exceeds 32 KiB")
                body.extend(chunk)
    except TimeoutError:
        raise Denial(408, "request_timeout", "Request body arrived too slowly") from None
    except ClientDisconnect:
        raise Denial(400, "incomplete_request", "Request body was interrupted") from None
    try:
        if yaml_input:
            source = body.decode("utf-8")
            parser = YAML(typ="safe", pure=True)
            depth = 0
            for event in parser.parse(source):
                if isinstance(event, AliasEvent) or getattr(event, "tag", None):
                    raise ValueError("YAML aliases and tags are disabled")
                if isinstance(event, CollectionStartEvent):
                    depth += 1
                    if depth > 12:
                        raise ValueError("Workflow too deeply nested")
                if isinstance(event, CollectionEndEvent):
                    depth -= 1
            data = model.model_validate_json(json.dumps(parser.load(source), allow_nan=False))
        else:
            json.loads(body, object_pairs_hook=unique_json_object)
            data = model.model_validate_json(body)
        if isinstance(
            data,
            (
                WorkflowSpec,
                PortableWorkflowBundle,
                AgentSpec,
                PortableAgentBundle,
                PlaygroundTurnRequest,
                TeamSpec,
                TeamRunRequest,
                ArenaRunRequest,
                StatePatch,
                MemoryWrite,
                EvalSuiteRequest,
                ScheduleCreate,
            ),
        ) and contains_secret(data.model_dump()):
            raise Denial(
                422, "secret_detected", "Remove credentials and private keys before saving"
            )
        return data
    except (ValueError, RecursionError, TypeError, YAMLError):
        raise Denial(422, "invalid_request", "Request does not match the v1 schema") from None


def create_app(
    profile: LocalProfile | None,
    port: int,
    token_digest: bytes,
    config: GatewayConfig | None = None,
    qdrant_port: int | None = None,
    disable_fixture_tools: bool = False,
    enable_plugins: bool = False,
    enable_mcp: bool = False,
    enable_mcp_server: bool = False,
    enable_artifacts: bool = False,
    enable_ui: bool = False,
    hosted_auth: HostedIdentityConfig | None = None,
    engine_override: AsyncEngine | None = None,
) -> FastAPI:
    host = f"{LOCAL_BIND}:{port}"
    origin = f"http://{host}"
    valid_hosts = (
        set(hosted_auth.allowed_hosts)
        if hosted_auth is not None
        else ({host, LOCAL_BIND} if port == 80 else {host})
    )
    jwt_auth = JwtAuthenticator(hosted_auth) if hosted_auth is not None else None
    if engine_override is not None:
        engine = engine_override
    elif profile is not None:
        engine = sqlite_engine(profile.database)
    else:
        raise ValueError("Provide either a LocalProfile or an explicit AsyncEngine")
    registry = ToolRegistry(enabled=not disable_fixture_tools, enable_artifacts=enable_artifacts)
    sandbox = PolicyEnforcedSandbox()
    if enable_plugins and registry.enabled and profile is not None:
        activate(profile, registry)
    mcp_config = (
        load_mcp_config(profile)
        if (enable_mcp and registry.enabled and profile is not None)
        else None
    )
    mcp_manager = (
        create_streamable_http_manager(engine, registry, LOCAL_WORKSPACE, "local-owner")
        if enable_mcp_server
        else None
    )
    index = Qdrant(qdrant_port) if qdrant_port else None
    gateway = ModelGateway(engine, config) if config is not None else None
    agent_runtime = AgentRuntime(engine, registry, gateway, index)
    team_orchestrator = TeamOrchestrator(engine, agent_runtime)
    arena_service = ModelArenaService(engine, gateway)

    wake_worker = asyncio.Event()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        stop = asyncio.Event()
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(storage(engine))
            if mcp_config is not None:
                await activate_mcp(mcp_config, registry)
            if mcp_manager is not None:
                await stack.enter_async_context(mcp_manager.run())
            tasks = await stack.enter_async_context(asyncio.TaskGroup())
            tasks.create_task(work_fixtures(engine, stop, registry, wake_worker, gateway))
            tasks.create_task(project_loop(engine, index, stop))
            tasks.create_task(schedule_loop(engine, stop, wake_worker))
            try:
                yield
            finally:
                stop.set()
                wake_worker.set()

    app = FastAPI(
        title="AgentOS",
        version="1",
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = uuid4().hex
        hosts = request.headers.getlist("host")
        origins = request.headers.getlist("origin")
        response: Response
        if len(hosts) != 1 or hosts[0] not in valid_hosts:
            response = problem(request, 400, "invalid_host", "Use the configured loopback address")
        elif any(
            key in {"forwarded", "x-real-ip"} or key.startswith("x-forwarded-")
            for key in request.headers
        ):
            response = problem(request, 400, "unexpected_proxy", "Proxy headers are disabled")
        elif (
            origins
            and origins != [origin]
            and not (port == 80 and origins == [f"http://{LOCAL_BIND}"])
        ):
            response = problem(request, 403, "invalid_origin", "Origin must match the local API")
        else:
            try:
                response = await call_next(request)
            except Exception:
                emit("request_failed", request_id=request.state.request_id)
                response = problem(request, 500, "internal_error", "Internal server error")
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(Denial)
    async def access_denied(request: Request, exc: Denial) -> JSONResponse:
        headers = AUTH_CHALLENGE if exc.status == 401 else None
        return problem(request, exc.status, exc.code, exc.title, headers)

    @app.exception_handler(AuthError)
    async def auth_error(request: Request, exc: AuthError) -> JSONResponse:
        headers = AUTH_CHALLENGE if exc.status == 401 else None
        return problem(request, exc.status, exc.code, exc.title, headers)

    @app.exception_handler(RunRejected)
    async def run_rejected(request: Request, exc: RunRejected) -> JSONResponse:
        outcomes = {
            "idempotency_conflict": (409, "Idempotency key is tied to another run request"),
            "queue_full": (429, "The local run queue is full"),
            "workflow_not_found": (404, "Workflow revision not found"),
            "run_terminal": (409, "Run completed before cancellation"),
        }
        status, title = outcomes[exc.code]
        return problem(request, status, exc.code, title)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, _: SQLAlchemyError) -> JSONResponse:
        emit("database_unavailable", request_id=request.state.request_id)
        return problem(request, 503, "not_ready", "Storage is unavailable")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        known = {404: ("not_found", "Resource not found"), 405: ("method", "Method not allowed")}
        code, title = known.get(exc.status_code, ("http_error", "Request failed"))
        allow = (exc.headers or {}).get("Allow")
        return problem(request, exc.status_code, code, title, {"Allow": allow} if allow else None)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, _: RequestValidationError) -> JSONResponse:
        return problem(request, 422, "invalid_request", "Request does not match the v1 schema")

    @app.get("/health/live", response_model=Liveness)
    async def live() -> Liveness:
        return Liveness()

    @app.get(
        "/health/ready",
        response_model=Readiness,
        responses={503: problem_docs("Storage is unavailable or requires migration")},
    )
    async def ready(request: Request) -> Readiness | JSONResponse:
        try:
            async with engine.connect() as connection:
                if jwt_auth is not None:
                    jwt_auth.check_configuration()
                    if await schema_ready(connection):
                        return Readiness()
                elif await local_storage_ready(connection):
                    return Readiness()
        except AuthError:
            return problem(request, 503, "not_ready", "Hosted authentication is unavailable")
        except SQLAlchemyError:
            emit("database_unavailable", request_id=request.state.request_id)
        return problem(request, 503, "not_ready", "Storage is unavailable or requires migration")

    async def workspace_scope(
        request: Request,
        authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    ) -> LocalPrincipal:
        if authorization is None or len(request.headers.getlist("authorization")) != 1:
            raise Denial(401, "unauthenticated", "A valid local bearer credential is required")
        if jwt_auth is not None:
            principal = jwt_auth.verify(authorization.credentials)
            async with engine.connect() as db:
                repository = WorkspaceRepository(db, principal.workspace_id)
                if await repository.get(principal.workspace_id) is None:
                    raise Denial(404, "not_found", "Workspace not found")
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                action: Literal["admin", "approve", "write"]
                if request.url.path == "/api/v1/memory/rebuild":
                    action = "admin"
                elif "/approvals/" in request.url.path or request.url.path.endswith("/approve"):
                    action = "approve"
                else:
                    action = "write"
                require_role(principal, action)
            return LocalPrincipal(
                workspace_id=principal.workspace_id,
                actor_id=principal.actor_id,
                role=principal.role,
            )
        if len(authorization.credentials) != 43 or not authorization.credentials.isascii():
            raise Denial(401, "unauthenticated", "A valid local bearer credential is required")
        candidate = hashlib.sha256(authorization.credentials.encode("ascii")).digest()
        if not hmac.compare_digest(token_digest, candidate):
            raise Denial(401, "unauthenticated", "A valid local bearer credential is required")
        return LocalPrincipal(workspace_id=LOCAL_WORKSPACE, actor_id="local-owner", role="admin")

    @app.get(
        "/api/v1/workspaces/{workspace_id}",
        response_model=WorkspaceView,
        responses={
            401: problem_docs("A valid local bearer credential is required"),
            404: problem_docs("Workspace not found"),
            422: problem_docs("Request does not match the v1 schema"),
            503: problem_docs("Storage is unavailable"),
        },
    )
    async def workspace(
        request: Request,
        workspace_id: Annotated[str, Path(pattern=r"^[a-z0-9_-]{1,64}$")],
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> WorkspaceView:
        try:
            async with engine.connect() as connection:
                view = await WorkspaceRepository(connection, scope.workspace_id).get(workspace_id)
        except SQLAlchemyError:
            emit("database_unavailable", request_id=request.state.request_id)
            raise Denial(503, "not_ready", "Storage is unavailable") from None
        if view is None:
            raise Denial(404, "not_found", "Workspace not found")
        return view

    @app.post(
        "/api/v1/workflows/{workflow_id}/validate",
        response_model=WorkflowRevision,
        responses={422: problem_docs("Invalid workflow")},
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/WorkflowSpec"}},
                    "application/yaml": {"schema": {"type": "string"}},
                },
            }
        },
    )
    async def validate_workflow(
        request: Request,
        workflow_id: ResourceId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> WorkflowRevision:
        spec = await read_json(request, WorkflowSpec)
        try:
            plan = compile_workflow(spec)
        except InvalidWorkflow as exc:
            raise Denial(422, exc.code, exc.title) from None
        return WorkflowRevision(workflow_id=workflow_id, revision=plan.revision, spec=spec)

    @app.post(
        "/api/v1/workflows/{workflow_id}/revisions",
        response_model=WorkflowRevision,
        responses={
            201: {"model": WorkflowRevision, "description": "Workflow revision created"},
            401: problem_docs("A valid local bearer credential is required"),
            408: problem_docs("Workflow request timed out"),
            413: problem_docs("Workflow request exceeds 32 KiB"),
            415: problem_docs("Submit the workflow as application/json"),
            422: problem_docs("Workflow specification is invalid"),
            503: problem_docs("Storage is unavailable"),
        },
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/WorkflowSpec"}},
                    "application/yaml": {"schema": {"type": "string"}},
                },
            }
        },
    )
    async def publish_workflow(
        request: Request,
        response: Response,
        workflow_id: ResourceId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> WorkflowRevision:
        spec = await read_json(request, WorkflowSpec)
        try:
            plan = compile_workflow(spec)
        except InvalidWorkflow as exc:
            raise Denial(422, exc.code, exc.title) from None
        try:
            async with engine.begin() as connection:
                repo = WorkflowRepository(connection, scope.workspace_id)
                created = await repo.publish(
                    workflow_id, plan, actor_id=scope.actor_id, request_id=request.state.request_id
                )
        except SQLAlchemyError:
            emit("database_unavailable", request_id=request.state.request_id)
            raise Denial(503, "not_ready", "Storage is unavailable") from None
        response.status_code = 201 if created else 200
        response.headers["Location"] = f"/api/v1/workflows/{workflow_id}/revisions/{plan.revision}"
        return WorkflowRevision(workflow_id=workflow_id, revision=plan.revision, spec=spec)

    @app.get("/api/v1/workflows", response_model=list[WorkflowSummary])
    async def list_workflows(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> list[WorkflowSummary]:
        async with engine.connect() as connection:
            return await WorkflowRepository(connection, scope.workspace_id).list_revisions(
                limit=limit
            )

    @app.get("/api/v1/templates", response_model=list[WorkflowTemplate])
    async def list_templates(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> list[WorkflowTemplate]:
        return builtin_templates()

    @app.post(
        "/api/v1/workflows/import",
        response_model=WorkflowRevision,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": PortableWorkflowBundle.model_json_schema()}
                },
            }
        },
    )
    async def import_workflow_bundle(
        request: Request,
        response: Response,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> WorkflowRevision:
        bundle = await read_json(request, PortableWorkflowBundle)
        try:
            plan = verify_workflow_bundle(bundle)
        except InvalidWorkflow as exc:
            raise Denial(422, exc.code, exc.title) from None
        try:
            async with engine.begin() as connection:
                repo = WorkflowRepository(connection, scope.workspace_id)
                created = await repo.publish(
                    bundle.workflow_id,
                    plan,
                    actor_id=scope.actor_id,
                    request_id=request.state.request_id,
                )
        except SQLAlchemyError:
            emit("database_unavailable", request_id=request.state.request_id)
            raise Denial(503, "not_ready", "Storage is unavailable") from None
        response.status_code = 201 if created else 200
        response.headers["Location"] = (
            f"/api/v1/workflows/{bundle.workflow_id}/revisions/{plan.revision}"
        )
        return WorkflowRevision(
            workflow_id=bundle.workflow_id, revision=plan.revision, spec=bundle.spec
        )

    @app.get(
        "/api/v1/workflows/{workflow_id}/revisions/{revision}/export",
        response_model=PortableWorkflowBundle,
    )
    async def export_workflow(
        request: Request,
        workflow_id: ResourceId,
        revision: RevisionId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> PortableWorkflowBundle:
        try:
            async with engine.connect() as connection:
                view = await WorkflowRepository(connection, scope.workspace_id).get(
                    workflow_id, revision
                )
        except SQLAlchemyError:
            emit("database_unavailable", request_id=request.state.request_id)
            raise Denial(503, "not_ready", "Storage is unavailable") from None
        if view is None:
            raise Denial(404, "not_found", "Workflow revision not found")
        return export_workflow_bundle(view)

    @app.get(
        "/api/v1/workflows/{workflow_id}/revisions/{revision}",
        response_model=WorkflowRevision,
        responses={
            401: problem_docs("A valid local bearer credential is required"),
            404: problem_docs("Workflow revision not found"),
            422: problem_docs("Request does not match the v1 schema"),
            503: problem_docs("Storage is unavailable"),
        },
    )
    async def get_workflow(
        request: Request,
        workflow_id: ResourceId,
        revision: RevisionId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> WorkflowRevision:
        try:
            async with engine.connect() as connection:
                repo = WorkflowRepository(connection, scope.workspace_id)
                view = await repo.get(workflow_id, revision)
        except SQLAlchemyError:
            emit("database_unavailable", request_id=request.state.request_id)
            raise Denial(503, "not_ready", "Storage is unavailable") from None
        if view is None:
            raise Denial(404, "not_found", "Workflow revision not found")
        return view

    run_errors: dict[int | str, dict[str, object]] = {
        401: problem_docs("A valid local bearer credential is required"),
        404: problem_docs("Resource not found"),
        422: problem_docs("Request does not match the v1 schema"),
        503: problem_docs("Storage is unavailable"),
    }

    @app.post(
        "/api/v1/runs",
        response_model=RunView,
        responses=run_errors
        | {
            202: {"model": RunView, "description": "Run queued"},
            409: problem_docs("Idempotency key conflicts"),
            429: problem_docs("The local run queue is full"),
        },
        openapi_extra={
            "parameters": [
                {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": True,
                    "schema": {"type": "string", "pattern": IDEMPOTENCY_KEY.pattern},
                }
            ],
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": RunRequest.model_json_schema()}},
            },
        },
    )
    async def admit_run(
        request: Request,
        response: Response,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> RunView:
        keys = request.headers.getlist("idempotency-key")
        if len(keys) != 1 or IDEMPOTENCY_KEY.fullmatch(keys[0]) is None:
            raise Denial(422, "invalid_idempotency_key", "Supply one valid Idempotency-Key header")
        submission = await read_json(request, RunRequest)
        async with engine.begin() as connection:
            repo = RunRepository(connection, scope.workspace_id)
            view, created = await repo.admit(submission, scope.actor_id, keys[0])
        if created:
            wake_worker.set()
        response.status_code = 202 if created else 200
        response.headers["Location"] = f"/api/v1/runs/{view.id}"
        return view

    @app.get("/api/v1/runs", response_model=list[RunView], responses=run_errors)
    async def list_runs(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[RunView]:
        async with engine.connect() as connection:
            return await RunRepository(connection, scope.workspace_id).list_runs(limit=limit)

    @app.get("/api/v1/runs/{run_id}", response_model=RunView, responses=run_errors)
    async def get_run(
        run_id: RunId, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
    ) -> RunView:
        async with engine.connect() as connection:
            view = await RunRepository(connection, scope.workspace_id).get(run_id)
        if view is None:
            raise Denial(404, "not_found", "Run not found")
        return view

    @app.get("/api/v1/runs/{run_id}/events", response_model=list[RunEvent], responses=run_errors)
    async def get_run_events(
        run_id: RunId, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
    ) -> list[RunEvent]:
        async with engine.connect() as connection:
            repo = RunRepository(connection, scope.workspace_id)
            if await repo.get(run_id) is None:
                raise Denial(404, "not_found", "Run not found")
            return await repo.events(run_id)

    @app.post(
        "/api/v1/runs/{run_id}/cancel",
        response_model=RunView,
        responses=run_errors | {409: problem_docs("Run completed before cancellation")},
    )
    async def cancel_run(
        run_id: RunId, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
    ) -> RunView:
        async with engine.begin() as connection:
            view = await RunRepository(connection, scope.workspace_id).cancel(run_id)
        if view is None:
            raise Denial(404, "not_found", "Run not found")
        return view

    @app.get("/api/v1/runs/{run_id}/steps", response_model=list[StepView], responses=run_errors)
    async def inspect_steps(
        run_id: RunId, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
    ) -> list[StepView]:
        async with engine.connect() as connection:
            if await RunRepository(connection, scope.workspace_id).get(run_id) is None:
                raise Denial(404, "not_found", "Run not found")
            return await RunKey(scope.workspace_id, run_id).inspect(connection)

    @app.get("/api/v1/tools")
    async def catalog(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> list[ToolManifest]:
        return registry.catalog()

    @app.get("/api/v1/mcp/servers", response_model=list[McpServerSummary])
    async def list_mcp_servers(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> list[McpServerSummary]:
        return registry.mcp_servers()

    @app.get("/api/v1/runs/{run_id}/tools", responses=run_errors)
    async def operations(
        run_id: RunId, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
    ) -> list[ToolOperation]:
        async with engine.connect() as connection:
            if await RunRepository(connection, scope.workspace_id).get(run_id) is None:
                raise Denial(404, "not_found", "Run not found")
            return await inspect_tools(connection, RunKey(scope.workspace_id, run_id))

    if mcp_manager is not None:
        manager = mcp_manager

        class McpEndpoint:
            async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
                request = Request(scope, receive)
                auth_headers = request.headers.getlist("authorization")
                raw_header = auth_headers[0] if len(auth_headers) == 1 else ""
                scheme, _, creds = raw_header.partition(" ")
                if (
                    scheme.lower() != "bearer"
                    or len(creds) != 43
                    or not creds.isascii()
                    or not hmac.compare_digest(
                        token_digest, hashlib.sha256(creds.encode("ascii")).digest()
                    )
                ):
                    resp = problem(
                        request,
                        401,
                        "unauthenticated",
                        "A valid local bearer credential is required",
                        AUTH_CHALLENGE,
                    )
                    await resp(scope, receive, send)
                    return
                await manager.handle_request(scope, receive, send)

        app.router.routes.append(
            Route(
                "/mcp",
                endpoint=McpEndpoint(),
                methods=["GET", "POST", "DELETE"],
                include_in_schema=False,
            )
        )

    @app.exception_handler(Conflict)
    async def conflict(request: Request, _: Conflict) -> JSONResponse:
        return problem(
            request, 409, "revision_conflict", "Check the current revision or memory capacity"
        )

    @app.exception_handler(Missing)
    async def missing(request: Request, _: Missing) -> JSONResponse:
        return problem(request, 404, "not_found", "Resource not found")

    @app.exception_handler(ApprovalError)
    async def approval_error(request: Request, exc: ApprovalError) -> JSONResponse:
        return problem(request, exc.status, exc.code, exc.title)

    @app.exception_handler(AgentStudioError)
    async def agent_studio_error(request: Request, exc: AgentStudioError) -> JSONResponse:
        return problem(request, exc.status, exc.code, exc.title)

    @app.post(
        "/api/v1/agents/{agent_id}/validate",
        response_model=AgentRevision,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": AgentSpec.model_json_schema()}},
            }
        },
    )
    async def validate_agent(
        request: Request,
        agent_id: ResourceId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> AgentRevision:
        spec = await read_json(request, AgentSpec)
        revision, _ = canonical_agent_spec(spec)
        async with engine.connect() as db:
            ts = await now_ms(db)
        return AgentRevision(
            agent_id=agent_id,
            revision=revision,
            version=0,
            created_by=scope.actor_id,
            created_at=ts,
            spec=spec,
        )

    @app.post(
        "/api/v1/agents/{agent_id}/revisions",
        response_model=AgentRevision,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": AgentSpec.model_json_schema()}},
            }
        },
    )
    async def publish_agent(
        request: Request,
        response: Response,
        agent_id: ResourceId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> AgentRevision:
        spec = await read_json(request, AgentSpec)
        async with engine.begin() as db:
            rev, created = await AgentRepository(db, scope.workspace_id).publish(
                agent_id, spec, actor_id=scope.actor_id, request_id=request.state.request_id
            )
        response.status_code = 201 if created else 200
        response.headers["Location"] = f"/api/v1/agents/{agent_id}/revisions/{rev.revision}"
        return rev

    @app.get("/api/v1/agents", response_model=list[AgentSummary])
    async def list_agents(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        latest_only: bool = True,
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> list[AgentSummary]:
        async with engine.connect() as db:
            return await AgentRepository(db, scope.workspace_id).list_agents(
                latest_only=latest_only, limit=limit
            )

    @app.get("/api/v1/agents/{agent_id}/revisions", response_model=list[AgentRevision])
    async def list_agent_revisions(
        agent_id: ResourceId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> list[AgentRevision]:
        async with engine.connect() as db:
            revs = await AgentRepository(db, scope.workspace_id).list_revisions(agent_id)
        if not revs:
            raise Denial(404, "not_found", "Agent not found")
        return revs

    @app.get("/api/v1/agents/{agent_id}/revisions/{revision}", response_model=AgentRevision)
    async def get_agent_revision(
        agent_id: ResourceId,
        revision: RevisionId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> AgentRevision:
        async with engine.connect() as db:
            rev = await AgentRepository(db, scope.workspace_id).get(agent_id, revision)
        if rev is None:
            raise Denial(404, "not_found", "Agent revision not found")
        return rev

    @app.post(
        "/api/v1/agents/{agent_id}/duplicate",
        status_code=201,
        response_model=AgentRevision,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": AgentDuplicateRequest.model_json_schema()}
                },
            }
        },
    )
    async def duplicate_agent(
        agent_id: ResourceId,
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        revision: RevisionId | None = None,
    ) -> AgentRevision:
        body = await read_json(request, AgentDuplicateRequest)
        async with engine.begin() as db:
            return await AgentRepository(db, scope.workspace_id).duplicate(
                agent_id,
                revision,
                body,
                actor_id=scope.actor_id,
                request_id=request.state.request_id,
            )

    @app.get(
        "/api/v1/agents/{agent_id}/revisions/{revision}/export",
        response_model=PortableAgentBundle,
    )
    async def export_agent(
        agent_id: ResourceId,
        revision: RevisionId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> PortableAgentBundle:
        async with engine.connect() as db:
            rev = await AgentRepository(db, scope.workspace_id).get(agent_id, revision)
        if rev is None:
            raise Denial(404, "not_found", "Agent revision not found")
        return export_agent_bundle(rev)

    @app.post(
        "/api/v1/agents/import",
        response_model=AgentRevision,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": PortableAgentBundle.model_json_schema()}
                },
            }
        },
    )
    async def import_agent(
        request: Request,
        response: Response,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> AgentRevision:
        bundle = await read_json(request, PortableAgentBundle)
        verify_agent_bundle(bundle)
        async with engine.begin() as db:
            rev, created = await AgentRepository(db, scope.workspace_id).publish(
                bundle.agent_id,
                bundle.spec,
                actor_id=scope.actor_id,
                request_id=request.state.request_id,
            )
        response.status_code = 201 if created else 200
        response.headers["Location"] = f"/api/v1/agents/{rev.agent_id}/revisions/{rev.revision}"
        return rev

    @app.get(
        "/api/v1/agents/{agent_id}/revisions/{revision}/agent-card",
        response_model=A2AAgentCard,
    )
    async def get_agent_card(
        agent_id: ResourceId,
        revision: RevisionId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> A2AAgentCard:
        async with engine.connect() as db:
            rev = await AgentRepository(db, scope.workspace_id).get(agent_id, revision)
        if rev is None:
            raise Denial(404, "not_found", "Agent revision not found")
        return build_a2a_agent_card(rev)

    @app.post(
        "/api/v1/agents/{agent_id}/revisions/{revision}/workflow-preview",
        response_model=WorkflowSpec,
    )
    async def preview_agent_workflow(
        agent_id: ResourceId,
        revision: RevisionId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> WorkflowSpec:
        async with engine.connect() as db:
            rev = await AgentRepository(db, scope.workspace_id).get(agent_id, revision)
        if rev is None:
            raise Denial(404, "not_found", "Agent revision not found")
        return compile_agent_workflow_preview(rev.agent_id, rev.spec)

    @app.post(
        "/api/v1/agents/{agent_id}/run",
        response_model=PlaygroundTurnView,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": PlaygroundTurnRequest.model_json_schema()}
                },
            }
        },
    )
    async def run_agent_once(
        agent_id: ResourceId,
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        revision: RevisionId | None = None,
    ) -> PlaygroundTurnView:
        turn_req = await read_json(request, PlaygroundTurnRequest)
        async with engine.begin() as db:
            session = await PlaygroundRepository(
                db, scope.workspace_id, scope.actor_id
            ).create_session(
                PlaygroundSessionCreate(
                    agent_id=agent_id,
                    agent_revision=revision,
                    title=f"Studio run: {agent_id}",
                )
            )
        return await agent_runtime.run_playground_turn(
            workspace_id=scope.workspace_id,
            actor_id=scope.actor_id,
            session_id=session.id,
            request=turn_req,
            request_id=request.state.request_id,
        )

    # Agent Playground endpoints
    @app.post(
        "/api/v1/playground/sessions",
        status_code=201,
        response_model=PlaygroundSessionView,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": PlaygroundSessionCreate.model_json_schema()}
                },
            }
        },
    )
    async def create_playground_session(
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> PlaygroundSessionView:
        body = await read_json(request, PlaygroundSessionCreate)
        async with engine.begin() as db:
            return await PlaygroundRepository(
                db, scope.workspace_id, scope.actor_id
            ).create_session(body)

    @app.get("/api/v1/playground/sessions", response_model=list[PlaygroundSessionView])
    async def list_playground_sessions(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[PlaygroundSessionView]:
        async with engine.connect() as db:
            return await PlaygroundRepository(db, scope.workspace_id, scope.actor_id).list_sessions(
                limit=limit
            )

    @app.get("/api/v1/playground/sessions/{session_id}", response_model=PlaygroundSessionDetail)
    async def get_playground_session(
        session_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> PlaygroundSessionDetail:
        async with engine.connect() as db:
            return await PlaygroundRepository(db, scope.workspace_id, scope.actor_id).get_detail(
                session_id
            )

    @app.post(
        "/api/v1/playground/sessions/{session_id}/turns",
        response_model=PlaygroundTurnView,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": PlaygroundTurnRequest.model_json_schema()}
                },
            }
        },
    )
    async def run_playground_turn(
        session_id: RunId,
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> PlaygroundTurnView:
        body = await read_json(request, PlaygroundTurnRequest)
        return await agent_runtime.run_playground_turn(
            workspace_id=scope.workspace_id,
            actor_id=scope.actor_id,
            session_id=session_id,
            request=body,
            request_id=request.state.request_id,
        )

    @app.post(
        "/api/v1/playground/sessions/{session_id}/turns/stream",
        response_class=StreamingResponse,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": PlaygroundTurnRequest.model_json_schema()}
                },
            }
        },
        responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
    )
    async def stream_playground_turn(
        session_id: RunId,
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> StreamingResponse:
        body = await read_json(request, PlaygroundTurnRequest)
        events = agent_runtime.run_playground_turn_stream(
            workspace_id=scope.workspace_id,
            actor_id=scope.actor_id,
            session_id=session_id,
            request=body,
            request_id=request.state.request_id,
        )
        first = await anext(events)

        async def stream_body() -> AsyncIterator[str]:
            async with aclosing(events):
                yield "data: " + first.model_dump_json(exclude_none=True) + "\n\n"
                try:
                    async for event in events:
                        yield "data: " + event.model_dump_json(exclude_none=True) + "\n\n"
                except (AgentStudioError, ProviderError, SQLAlchemyError) as exc:
                    code = (
                        exc.code
                        if isinstance(exc, (AgentStudioError, ProviderError))
                        else "storage_unavailable"
                    )
                    failure = PlaygroundStreamEvent(
                        type="error", turn_id=first.turn_id, code=code, detail=str(exc)
                    )
                    yield "data: " + failure.model_dump_json(exclude_none=True) + "\n\n"

        return StreamingResponse(stream_body(), media_type="text/event-stream")

    @app.post("/api/v1/playground/turns/{turn_id}/cancel", response_model=PlaygroundTurnView)
    async def cancel_playground_turn(
        turn_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> PlaygroundTurnView:
        return await agent_runtime.cancel_turn(scope.workspace_id, scope.actor_id, turn_id)

    @app.post("/api/v1/playground/turns/{turn_id}/retry", response_model=PlaygroundTurnView)
    async def retry_playground_turn(
        turn_id: RunId,
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> PlaygroundTurnView:
        return await agent_runtime.retry_turn(
            scope.workspace_id, scope.actor_id, turn_id, request.state.request_id
        )

    @app.post(
        "/api/v1/playground/turns/{turn_id}/approve",
        response_model=PlaygroundTurnView,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": PlaygroundApprovalRequest.model_json_schema()}
                },
            }
        },
    )
    async def approve_playground_turn(
        turn_id: RunId,
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> PlaygroundTurnView:
        body = await read_json(request, PlaygroundApprovalRequest)
        return await agent_runtime.decide_turn_approval(
            scope.workspace_id, scope.actor_id, turn_id, body, request.state.request_id
        )

    @app.get("/api/v1/playground/sessions/{session_id}/report", response_model=PlaygroundReport)
    async def export_playground_report(
        session_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> PlaygroundReport:
        async with engine.connect() as db:
            return await PlaygroundRepository(db, scope.workspace_id, scope.actor_id).build_report(
                session_id
            )

    # Multi-Agent Teams endpoints
    @app.exception_handler(TeamError)
    async def team_error(request: Request, exc: TeamError) -> JSONResponse:
        return problem(request, exc.status, exc.code, exc.title)

    @app.post(
        "/api/v1/teams/{team_id}/validate",
        response_model=TeamRevision,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": TeamSpec.model_json_schema()}},
            }
        },
    )
    async def validate_team(
        request: Request,
        team_id: ResourceId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> TeamRevision:
        spec = await read_json(request, TeamSpec)
        validate_delegation_graph(spec)
        rev_hash, _ = canonical_team_spec(spec)
        async with engine.connect() as db:
            ts = await now_ms(db)
        return TeamRevision(
            team_id=team_id,
            revision=rev_hash,
            version=0,
            created_by=scope.actor_id,
            created_at=ts,
            spec=spec,
        )

    @app.post(
        "/api/v1/teams/{team_id}/revisions",
        response_model=TeamRevision,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": TeamSpec.model_json_schema()}},
            }
        },
    )
    async def publish_team(
        request: Request,
        response: Response,
        team_id: ResourceId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> TeamRevision:
        spec = await read_json(request, TeamSpec)
        async with engine.begin() as db:
            rev, created = await TeamRepository(db, scope.workspace_id).publish(
                team_id, spec, actor_id=scope.actor_id, request_id=request.state.request_id
            )
        response.status_code = 201 if created else 200
        response.headers["Location"] = f"/api/v1/teams/{team_id}/revisions/{rev.revision}"
        return rev

    @app.get("/api/v1/teams", response_model=list[TeamSummary])
    async def list_teams(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> list[TeamSummary]:
        async with engine.connect() as db:
            return await TeamRepository(db, scope.workspace_id).list_teams(limit=limit)

    @app.get("/api/v1/teams/{team_id}/revisions/{revision}", response_model=TeamRevision)
    async def get_team_revision(
        team_id: ResourceId,
        revision: RevisionId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> TeamRevision:
        async with engine.connect() as db:
            rev = await TeamRepository(db, scope.workspace_id).get(team_id, revision)
        if rev is None:
            raise Denial(404, "not_found", "Team revision not found")
        return rev

    @app.post(
        "/api/v1/team-runs",
        response_model=TeamRunView,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": TeamRunRequest.model_json_schema()}},
            }
        },
    )
    async def run_team(
        request: Request,
        response: Response,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> TeamRunView:
        keys = request.headers.getlist("idempotency-key")
        if len(keys) != 1 or IDEMPOTENCY_KEY.fullmatch(keys[0]) is None:
            raise Denial(422, "invalid_idempotency_key", "Supply one valid Idempotency-Key header")
        body = await read_json(request, TeamRunRequest)
        view, created = await team_orchestrator.admit_and_run(
            workspace_id=scope.workspace_id,
            actor_id=scope.actor_id,
            idempotency_key=keys[0],
            request=body,
            request_id=request.state.request_id,
        )
        response.status_code = 201 if created else 200
        response.headers["Location"] = f"/api/v1/team-runs/{view.id}"
        return view

    @app.get("/api/v1/team-runs", response_model=list[TeamRunView])
    async def list_team_runs(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[TeamRunView]:
        async with engine.connect() as db:
            return await TeamRunRepository(db, scope.workspace_id).list_runs(limit=limit)

    @app.get("/api/v1/team-runs/{run_id}", response_model=TeamRunView)
    async def get_team_run(
        run_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> TeamRunView:
        async with engine.connect() as db:
            view = await TeamRunRepository(db, scope.workspace_id).get(run_id)
        if view is None:
            raise Denial(404, "not_found", "Team run not found")
        return view

    @app.post("/api/v1/team-runs/{run_id}/cancel", response_model=TeamRunView)
    async def cancel_team_run(
        run_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> TeamRunView:
        return await team_orchestrator.cancel_run(scope.workspace_id, run_id)

    @app.post(
        "/api/v1/team-runs/{run_id}/approve",
        response_model=TeamRunView,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": TeamApprovalDecision.model_json_schema()}
                },
            }
        },
    )
    async def approve_team_run(
        run_id: RunId,
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> TeamRunView:
        body = await read_json(request, TeamApprovalDecision)
        return await team_orchestrator.decide_approval(
            scope.workspace_id, scope.actor_id, run_id, body, request.state.request_id
        )

    @app.post("/api/v1/team-runs/{run_id}/resume", response_model=TeamRunView)
    async def resume_team_run(
        run_id: RunId,
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> TeamRunView:
        return await team_orchestrator.resume_run(
            scope.workspace_id, scope.actor_id, run_id, request.state.request_id
        )

    @app.get("/api/v1/agent-templates", response_model=list[AgentTemplateView])
    async def list_agent_templates(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> list[AgentTemplateView]:
        return builtin_agent_templates()

    @app.post(
        "/api/v1/agent-templates/{template_id}/instantiate",
        status_code=201,
        response_model=AgentTemplateInstantiateResult,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": AgentTemplateInstantiateRequest.model_json_schema()
                    }
                },
            }
        },
    )
    async def instantiate_template(
        template_id: ResourceId,
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> AgentTemplateInstantiateResult:
        body = await read_json(request, AgentTemplateInstantiateRequest)
        async with engine.begin() as db:
            return await instantiate_agent_template(
                db,
                scope.workspace_id,
                scope.actor_id,
                template_id,
                body,
                request.state.request_id,
            )

    # Model Arena endpoints
    @app.exception_handler(ArenaError)
    async def arena_error(request: Request, exc: ArenaError) -> JSONResponse:
        return problem(request, exc.status, exc.code, exc.title)

    @app.post(
        "/api/v1/arena/runs",
        status_code=201,
        response_model=ArenaRunView,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": ArenaRunRequest.model_json_schema()}},
            }
        },
    )
    async def run_arena_comparison(
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ArenaRunView:
        body = await read_json(request, ArenaRunRequest)
        return await arena_service.run_comparison(
            workspace_id=scope.workspace_id,
            actor_id=scope.actor_id,
            request=body,
        )

    @app.get("/api/v1/arena/runs", response_model=list[ArenaRunView])
    async def list_arena_runs(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[ArenaRunView]:
        async with engine.connect() as db:
            return await ArenaRepository(db, scope.workspace_id).list_runs(limit=limit)

    @app.get("/api/v1/arena/runs/{arena_id}", response_model=ArenaRunView)
    async def get_arena_run(
        arena_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ArenaRunView:
        async with engine.connect() as db:
            item = await ArenaRepository(db, scope.workspace_id).get(arena_id)
        if item is None:
            raise Denial(404, "not_found", "Arena comparison run not found")
        return item

    @app.get("/api/v1/approvals", response_model=list[ApprovalRequestView])
    async def list_approvals(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        status: Annotated[ApprovalStatus | None, Query()] = None,
    ) -> list[ApprovalRequestView]:
        async with engine.connect() as db:
            return await ApprovalRepository(db, scope.workspace_id).list(status=status)

    @app.get("/api/v1/approvals/{approval_id}", response_model=ApprovalRequestView)
    async def get_approval(
        approval_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ApprovalRequestView:
        async with engine.connect() as db:
            item = await ApprovalRepository(db, scope.workspace_id).get(approval_id)
        if item is None:
            raise Denial(404, "not_found", "Approval request not found")
        return item

    @app.post(
        "/api/v1/approvals/{approval_id}/decision",
        response_model=ApprovalRequestView,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": ApprovalDecision.model_json_schema()}},
            }
        },
    )
    async def decide_approval(
        approval_id: RunId,
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ApprovalRequestView:
        decision = await read_json(request, ApprovalDecision)
        async with engine.begin() as db:
            result = await ApprovalRepository(db, scope.workspace_id).decide(
                approval_id, scope.actor_id, decision
            )
        wake_worker.set()
        return result

    @app.get("/api/v1/artifacts", response_model=list[ArtifactView])
    async def list_artifacts(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        run_id: Annotated[str | None, Query(pattern=r"^[0-9a-f]{32}$")] = None,
    ) -> list[ArtifactView]:
        async with engine.connect() as db:
            return await ArtifactRepository(db, scope.workspace_id).list(run_id=run_id)

    @app.get("/api/v1/artifacts/{artifact_id}", response_model=ArtifactView)
    async def get_artifact(
        artifact_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ArtifactView:
        async with engine.connect() as db:
            item = await ArtifactRepository(db, scope.workspace_id).get(artifact_id)
        if item is None:
            raise Denial(404, "not_found", "Artifact not found")
        return item

    @app.get("/api/v1/sandbox/status", response_model=SandboxStatus)
    async def sandbox_status(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> SandboxStatus:
        return sandbox.status()

    @app.get("/api/v1/sandbox/policy", response_model=SandboxPolicyView)
    async def sandbox_policy(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> SandboxPolicyView:
        return sandbox.policy.to_view()

    @app.post(
        "/api/v1/sandbox/check",
        response_model=PolicyDecision,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": SandboxCheckRequest.model_json_schema()}
                },
            }
        },
    )
    async def sandbox_check(
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> PolicyDecision:
        body = await read_json(request, SandboxCheckRequest)
        return sandbox.check(
            SandboxRequest(
                command=body.command,
                args=body.args,
                timeout_seconds=body.timeout_seconds,
                network=body.network,
            )
        )

    @app.exception_handler(ObservabilityError)
    async def observability_error(request: Request, exc: ObservabilityError) -> JSONResponse:
        return problem(request, exc.status, exc.code, exc.title)

    @app.post(
        "/api/v1/evals/runs",
        status_code=201,
        response_model=EvalRunView,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": EvalSuiteRequest.model_json_schema()}},
            }
        },
    )
    async def run_eval_suite(
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> EvalRunView:
        suite = await read_json(request, EvalSuiteRequest)
        async with engine.begin() as db:
            return await EvalRepository(db, scope.workspace_id).run_suite(suite)

    @app.get("/api/v1/evals/runs", response_model=list[EvalRunView])
    async def list_eval_runs(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> list[EvalRunView]:
        async with engine.connect() as db:
            return await EvalRepository(db, scope.workspace_id).list()

    @app.get("/api/v1/evals/compare", response_model=EvalComparisonView)
    async def compare_eval_runs(
        baseline: Annotated[str, Query(pattern=r"^[0-9a-f]{32}$")],
        candidate: Annotated[str, Query(pattern=r"^[0-9a-f]{32}$")],
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> EvalComparisonView:
        async with engine.connect() as db:
            return await EvalRepository(db, scope.workspace_id).compare(baseline, candidate)

    @app.get("/api/v1/evals/runs/{eval_id}", response_model=EvalRunView)
    async def get_eval_run(
        eval_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> EvalRunView:
        async with engine.connect() as db:
            item = await EvalRepository(db, scope.workspace_id).get(eval_id)
        if item is None:
            raise Denial(404, "not_found", "Evaluation run not found")
        return item

    @app.get("/api/v1/traces", response_model=list[SpanView])
    async def list_traces(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        run_id: Annotated[str | None, Query(pattern=r"^[0-9a-f]{32}$")] = None,
        trace_id: Annotated[str | None, Query(pattern=r"^[0-9a-f]{32}$")] = None,
    ) -> list[SpanView]:
        async with engine.connect() as db:
            return await TraceRepository(db, scope.workspace_id).list_spans(
                run_id=run_id, trace_id=trace_id
            )

    @app.get("/api/v1/traces/{trace_id}/otlp")
    async def export_otlp_trace(
        trace_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> dict[str, Any]:
        async with engine.connect() as db:
            return await TraceRepository(db, scope.workspace_id).export_otlp(trace_id)

    @app.get("/api/v1/metrics", response_model=WorkspaceMetrics)
    async def workspace_metrics(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> WorkspaceMetrics:
        async with engine.connect() as db:
            return await collect_metrics(db, scope.workspace_id)

    @app.exception_handler(RecoveryError)
    async def recovery_error(request: Request, exc: RecoveryError) -> JSONResponse:
        return problem(request, exc.status, exc.code, exc.title)

    @app.get("/api/v1/runs/{run_id}/checkpoints", response_model=list[CheckpointView])
    async def list_checkpoints(
        run_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> list[CheckpointView]:
        async with engine.connect() as db:
            if await RunRepository(db, scope.workspace_id).get(run_id) is None:
                raise Denial(404, "not_found", "Run not found")
            return await CheckpointRepository(db, scope.workspace_id).list_for_run(run_id)

    @app.post("/api/v1/runs/{run_id}/replay", response_model=ReplayResult)
    async def replay_persisted_run(
        run_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ReplayResult:
        async with engine.connect() as db:
            return await replay_run(db, scope.workspace_id, run_id)

    @app.get("/api/v1/runs/{run_id}/diagnosis", response_model=RunDiagnosis)
    async def diagnose_persisted_run(
        run_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> RunDiagnosis:
        async with engine.connect() as db:
            return await diagnose_run(db, scope.workspace_id, run_id)

    @app.get("/api/v1/runs/{run_id}/flight-recorder", response_model=FlightRecorderBundle)
    async def export_run_flight_recorder(
        run_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> FlightRecorderBundle:
        async with engine.connect() as db:
            return await build_flight_recorder(db, scope.workspace_id, run_id)

    @app.post("/api/v1/checkpoints/{checkpoint_id}/fork", status_code=202, response_model=RunView)
    async def fork_checkpoint(
        checkpoint_id: RunId,
        request: Request,
        response: Response,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> RunView:
        keys = request.headers.getlist("idempotency-key")
        if len(keys) != 1 or IDEMPOTENCY_KEY.fullmatch(keys[0]) is None:
            raise Denial(422, "invalid_idempotency_key", "Supply one valid Idempotency-Key header")
        async with engine.begin() as db:
            view = await CheckpointRepository(db, scope.workspace_id).fork(
                checkpoint_id, scope.actor_id, keys[0]
            )
        wake_worker.set()
        response.headers["Location"] = f"/api/v1/runs/{view.id}"
        return view

    @app.post(
        "/api/v1/schedules",
        status_code=201,
        response_model=ScheduleView,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": ScheduleCreate.model_json_schema()}},
            }
        },
    )
    async def create_schedule(
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ScheduleView:
        body = await read_json(request, ScheduleCreate)
        async with engine.begin() as db:
            return await ScheduleRepository(db, scope.workspace_id).create(body, scope.actor_id)

    @app.get("/api/v1/schedules", response_model=list[ScheduleView])
    async def list_schedules(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> list[ScheduleView]:
        async with engine.connect() as db:
            return await ScheduleRepository(db, scope.workspace_id).list()

    @app.get("/api/v1/schedules/{schedule_id}", response_model=ScheduleView)
    async def get_schedule(
        schedule_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ScheduleView:
        async with engine.connect() as db:
            item = await ScheduleRepository(db, scope.workspace_id).get(schedule_id)
        if item is None:
            raise Denial(404, "not_found", "Schedule not found")
        return item

    @app.post("/api/v1/schedules/{schedule_id}/pause", response_model=ScheduleView)
    async def pause_schedule(
        schedule_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ScheduleView:
        async with engine.begin() as db:
            return await ScheduleRepository(db, scope.workspace_id).set_status(
                schedule_id, "paused"
            )

    @app.post("/api/v1/schedules/{schedule_id}/resume", response_model=ScheduleView)
    async def resume_schedule(
        schedule_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ScheduleView:
        async with engine.begin() as db:
            return await ScheduleRepository(db, scope.workspace_id).set_status(
                schedule_id, "active"
            )

    @app.post("/api/v1/schedules/{schedule_id}/cancel", response_model=ScheduleView)
    async def cancel_schedule(
        schedule_id: RunId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> ScheduleView:
        async with engine.begin() as db:
            return await ScheduleRepository(db, scope.workspace_id).set_status(
                schedule_id, "cancelled"
            )

    @app.post("/api/v1/schedules/{schedule_id}/trigger", status_code=202, response_model=RunView)
    async def trigger_schedule(
        schedule_id: RunId,
        response: Response,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> RunView:
        async with engine.begin() as db:
            view = await ScheduleRepository(db, scope.workspace_id).trigger_now(
                schedule_id, scope.actor_id
            )
        wake_worker.set()
        response.headers["Location"] = f"/api/v1/runs/{view.id}"
        return view

    def expected_revision(request: Request) -> int:
        values = request.headers.getlist("if-match")
        if len(values) != 1 or not re.fullmatch(r'"[1-9][0-9]{0,8}"', values[0]):
            raise Denial(428, "revision_required", "Supply a quoted numeric If-Match revision")
        return int(values[0][1:-1])

    def body_docs(model: type[BaseModel]) -> dict[str, Any]:
        return {
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": model.model_json_schema()}},
            }
        }

    @app.get("/api/v1/memory", response_model=list[MemoryItem])
    async def list_memory(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        limit: Annotated[int, Query(ge=1, le=512)] = 100,
    ) -> list[MemoryItem]:
        async with engine.connect() as db:
            return await MemoryStore(db, scope.workspace_id, scope.actor_id).list_items(limit=limit)

    @app.post("/api/v1/memory", status_code=201, openapi_extra=body_docs(MemoryWrite))
    async def create_memory(
        request: Request,
        response: Response,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> MemoryItem:
        data = await read_json(request, MemoryWrite)
        async with engine.begin() as db:
            item = await MemoryStore(db, scope.workspace_id, scope.actor_id).create(data)
        response.headers["ETag"] = f'"{item.revision}"'
        response.headers["Location"] = f"/api/v1/memory/{item.id}"
        return item

    @app.post("/api/v1/memory/search", openapi_extra=body_docs(MemoryQuery))
    async def search_memory(
        request: Request, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
    ) -> MemoryResults:
        data = await read_json(request, MemoryQuery)
        return await retrieve(engine, scope.workspace_id, scope.actor_id, data, index)

    @app.get("/api/v1/memory/index/status")
    async def index_status(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> IndexStatus:
        async with engine.connect() as db:
            pending = await MemoryStore(db, scope.workspace_id, scope.actor_id).pending()
        return IndexStatus(
            enabled=index is not None,
            pending=pending,
            collection=index.collection if index else None,
        )

    @app.post("/api/v1/memory/rebuild", status_code=202)
    async def rebuild_memory(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> dict[str, str]:
        if index is None:
            raise Denial(503, "index_disabled", "Configure a local vector service first")
        async with engine.begin() as db:
            await MemoryStore(db, scope.workspace_id, scope.actor_id).rebuild()
        return {"status": "queued"}

    @app.get("/api/v1/memory/{item_id}")
    async def read_memory(
        item_id: RunId,
        response: Response,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> MemoryItem:
        async with engine.connect() as db:
            item = await MemoryStore(db, scope.workspace_id, scope.actor_id).get(item_id)
        response.headers["ETag"] = f'"{item.revision}"'
        return item

    @app.put("/api/v1/memory/{item_id}", openapi_extra=body_docs(MemoryWrite))
    async def update_memory(
        item_id: RunId,
        request: Request,
        response: Response,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> MemoryItem:
        expected = expected_revision(request)
        data = await read_json(request, MemoryWrite)
        async with engine.begin() as db:
            item = await MemoryStore(db, scope.workspace_id, scope.actor_id).change(
                item_id, expected, data
            )
        assert item is not None
        response.headers["ETag"] = f'"{item.revision}"'
        return item

    @app.delete("/api/v1/memory/{item_id}")
    async def delete_memory(
        item_id: RunId, request: Request, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
    ) -> dict[str, str]:
        expected = expected_revision(request)
        async with engine.begin() as db:
            await MemoryStore(db, scope.workspace_id, scope.actor_id).change(
                item_id, expected, None
            )
        return {"status": "deleted"}

    @app.get("/api/v1/state/{session_id}")
    async def load_state(
        session_id: ResourceId, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
    ) -> StateRevision:
        async with engine.connect() as db:
            current = await MemoryStore(db, scope.workspace_id, scope.actor_id).load(session_id)
        if current is None:
            raise Missing
        return current

    @app.get("/api/v1/state/{session_id}/history", response_model=list[StateRevision])
    async def state_history(
        session_id: ResourceId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> list[StateRevision]:
        async with engine.connect() as db:
            return await MemoryStore(db, scope.workspace_id, scope.actor_id).history(
                session_id, limit=limit
            )

    @app.patch("/api/v1/state/{session_id}", openapi_extra=body_docs(StatePatch))
    async def patch_state(
        request: Request,
        session_id: ResourceId,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> StateRevision:
        patch = await read_json(request, StatePatch)
        async with engine.begin() as db:
            return await MemoryStore(db, scope.workspace_id, scope.actor_id).apply(
                session_id, patch
            )

    @app.get("/api/v1/models/presets", response_model=list[ProviderPreset])
    async def model_presets(
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> list[ProviderPreset]:
        return provider_presets()

    @app.post(
        "/api/v1/models/estimate",
        response_model=TokenEstimateResult,
        openapi_extra=body_docs(TokenEstimateRequest),
    )
    async def model_estimate(
        request: Request,
        scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
    ) -> TokenEstimateResult:
        body = await read_json(request, TokenEstimateRequest)
        return estimate_tokens(body, gateway)

    if gateway is not None:
        active_gateway = gateway

        async def model_input(request: Request, scope: LocalPrincipal) -> ModelRequest:
            data = await read_json(request, ModelRequest)
            if data.memory_query is None:
                return data
            query = MemoryQuery(query=data.memory_query, mode=data.memory_mode, limit=3)
            context = await retrieve(engine, scope.workspace_id, scope.actor_id, query, index)
            selected = [{"source": item.source, "content": item.content} for item in context.items]
            envelope, signals = frame_untrusted_memory(data.prompt, selected)
            if signals:
                async with engine.begin() as db:
                    ts = await now_ms(db)
                    await TraceRepository(db, scope.workspace_id).record_span(
                        trace_id=request.state.request_id,
                        name="guard:prompt_injection_detected",
                        kind="model",
                        status="error",
                        started_at=ts,
                        ended_at=ts,
                        attributes={"signals": ",".join(signals), "count": len(signals)},
                    )
            prompt = json.dumps(envelope, ensure_ascii=False)
            if len(prompt) > 16384:
                raise ProviderError("context_limit")
            return data.model_copy(update={"prompt": prompt})

        @app.exception_handler(ProviderError)
        async def provider_error(request: Request, exc: ProviderError) -> JSONResponse:
            status = {
                "budget_exhausted": 429,
                "gateway_busy": 429,
                "route_denied": 403,
                "egress_denied": 403,
                "non_local_denied": 403,
                "paid_denied_in_free_mode": 403,
                "unpriced_not_free": 422,
                "unpriced_route": 422,
                "context_limit": 422,
                "unsupported_capability": 422,
                "refused": 422,
                "missing_credential": 503,
                "circuit_open": 503,
                "provider_timeout": 504,
                "rate_limited": 429,
            }.get(exc.code, 502)
            return problem(request, status, exc.code, "Model request could not be fulfilled")

        schema = ModelRequest.model_json_schema(ref_template="#/components/schemas/{model}")
        model_schema = {
            "requestBody": {"required": True, "content": {"application/json": {"schema": schema}}}
        }
        definitions = schema.pop("$defs", {})
        default_openapi = app.openapi

        def gateway_openapi() -> dict[str, Any]:
            document = default_openapi()
            document["components"]["schemas"].update(definitions)
            return document

        app.openapi = gateway_openapi  # type: ignore[method-assign]

        @app.get("/api/v1/models/routes")
        async def model_routes(
            scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        ) -> list[ModelRoute]:
            return active_gateway.config.catalog()

        @app.get("/api/v1/models/budget")
        async def model_budget(
            scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        ) -> BudgetSnapshot:
            async with engine.connect() as db:
                return await budget_snapshot(db, scope.workspace_id, active_gateway.config)

        @app.get("/api/v1/models/health", response_model=list[ProviderHealthView])
        async def model_health(
            scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        ) -> list[ProviderHealthView]:
            return active_gateway.health_snapshot()

        @app.post("/api/v1/models/discover", response_model=list[ProviderDiscoveryResult])
        async def discover_models(
            scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        ) -> list[ProviderDiscoveryResult]:
            return await active_gateway.discover_providers()

        @app.get("/api/v1/models/analytics", response_model=GatewayAnalytics)
        async def model_analytics(
            scope: Annotated[LocalPrincipal, Depends(workspace_scope)],
        ) -> GatewayAnalytics:
            async with engine.connect() as db:
                return await gateway_analytics(db, scope.workspace_id)

        @app.post(
            "/api/v1/models/explain",
            response_model=RoutingExplanation,
            openapi_extra=model_schema,
        )
        async def explain_model_route(
            request: Request, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
        ) -> RoutingExplanation:
            body = await read_json(request, ModelRequest)
            return active_gateway.explain(body, streaming=False)

        @app.get("/api/v1/models/usage/{request_id}", response_model=list[UsageAttempt])
        async def usage_history(
            request_id: RunId, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
        ) -> list[UsageAttempt]:
            records = await inspect_usage(engine, scope.workspace_id, request_id)
            if not records:
                raise Denial(404, "not_found", "Model request not found")
            return records

        @app.post("/api/v1/models/generate", response_model=ModelResult, openapi_extra=model_schema)
        async def generate(
            request: Request, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
        ) -> ModelResult:
            body = await model_input(request, scope)
            return await active_gateway.generate(scope.workspace_id, body, request.state.request_id)

        @app.post(
            "/api/v1/models/stream",
            response_class=StreamingResponse,
            openapi_extra=model_schema,
            responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
        )
        async def stream_model(
            request: Request, scope: Annotated[LocalPrincipal, Depends(workspace_scope)]
        ) -> StreamingResponse:
            body = await model_input(request, scope)
            events = active_gateway.stream(scope.workspace_id, body, request.state.request_id)
            first = await anext(events)

            async def stream_body() -> AsyncIterator[str]:
                async with aclosing(events):
                    yield "data: " + first.model_dump_json(exclude_none=True) + "\n\n"
                    try:
                        async for event in events:
                            yield "data: " + event.model_dump_json(exclude_none=True) + "\n\n"
                    except (ProviderError, SQLAlchemyError) as exc:
                        code = exc.code if isinstance(exc, ProviderError) else "storage_unavailable"
                        failure = ModelEvent(type="error", code=code)
                        yield "data: " + failure.model_dump_json(exclude_none=True) + "\n\n"

            return StreamingResponse(stream_body(), media_type="text/event-stream")

    if enable_ui:
        ui_root = files("agentos_server").joinpath("ui")
        ui_headers = {
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'"
            ),
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        }
        ui_assets = {
            "index.html": ("text/html; charset=utf-8", ui_root.joinpath("index.html").read_bytes()),
            "styles.css": ("text/css; charset=utf-8", ui_root.joinpath("styles.css").read_bytes()),
            "app.js": (
                "application/javascript; charset=utf-8",
                ui_root.joinpath("app.js").read_bytes(),
            ),
        }

        @app.get("/ui", include_in_schema=False)
        async def ui_index() -> Response:
            media, content = ui_assets["index.html"]
            return Response(content=content, media_type=media, headers=ui_headers)

        @app.get("/ui/{asset}", include_in_schema=False)
        async def ui_asset(asset: str) -> Response:
            entry = ui_assets.get(asset)
            if entry is None:
                raise Denial(404, "not_found", "Resource not found")
            media, content = entry
            return Response(content=content, media_type=media, headers=ui_headers)

    return app
