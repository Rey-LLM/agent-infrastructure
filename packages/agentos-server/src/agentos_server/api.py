"""The loopback-only AgentOS HTTP composition root and v1 starter routes."""

import asyncio
import hashlib
import hmac
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated
from uuid import uuid4

from agentos.contracts import Liveness, Problem, Readiness, WorkspaceView
from agentos.workflows import ResourceId, RevisionId, WorkflowRevision, WorkflowSpec
from fastapi import Depends, FastAPI, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from agentos_server.database import WorkspaceRepository, local_storage_ready, sqlite_engine, storage
from agentos_server.diagnostics import emit
from agentos_server.profile import LOCAL_BIND, LOCAL_WORKSPACE, LocalProfile
from agentos_server.workflow import InvalidWorkflow, compile_workflow
from agentos_server.workflow_repository import WorkflowRepository

PROBLEM_MEDIA = "application/problem+json"
AUTH_CHALLENGE = {"WWW-Authenticate": "Bearer"}
bearer_scheme = HTTPBearer(auto_error=False)
WORKFLOW_BODY_LIMIT = 32 * 1024


@dataclass(frozen=True)
class LocalPrincipal:
    workspace_id: str
    actor_id: str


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


async def read_workflow(request: Request) -> WorkflowSpec:
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "application/json":
        raise Denial(415, "unsupported_media_type", "Submit the workflow as application/json")
    body = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(body) + len(chunk) > WORKFLOW_BODY_LIMIT:
                    raise Denial(413, "body_too_large", "Workflow request exceeds 32 KiB")
                body.extend(chunk)
    except TimeoutError:
        raise Denial(408, "request_timeout", "Workflow request body arrived too slowly") from None
    except ClientDisconnect:
        raise Denial(400, "incomplete_request", "Workflow request body was interrupted") from None
    try:
        json.loads(body, object_pairs_hook=unique_json_object)
        return WorkflowSpec.model_validate_json(body)
    except (ValueError, RecursionError):
        raise Denial(422, "invalid_request", "Request does not match the v1 schema") from None


def create_app(profile: LocalProfile, port: int, token_digest: bytes) -> FastAPI:
    host = f"{LOCAL_BIND}:{port}"
    origin = f"http://{host}"
    valid_hosts = {host, LOCAL_BIND} if port == 80 else {host}
    engine = sqlite_engine(profile.database)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with storage(engine):
            yield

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
                if await local_storage_ready(connection):
                    return Readiness()
        except SQLAlchemyError:
            emit("database_unavailable", request_id=request.state.request_id)
        return problem(request, 503, "not_ready", "Storage is unavailable or requires migration")

    async def workspace_scope(
        request: Request,
        authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    ) -> LocalPrincipal:
        if (
            authorization is None
            or len(request.headers.getlist("authorization")) != 1
            or len(authorization.credentials) != 43
            or not authorization.credentials.isascii()
        ):
            raise Denial(401, "unauthenticated", "A valid local bearer credential is required")
        candidate = hashlib.sha256(authorization.credentials.encode("ascii")).digest()
        if not hmac.compare_digest(token_digest, candidate):
            raise Denial(401, "unauthenticated", "A valid local bearer credential is required")
        return LocalPrincipal(workspace_id=LOCAL_WORKSPACE, actor_id="local-owner")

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
                    "application/json": {"schema": {"$ref": "#/components/schemas/WorkflowSpec"}}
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
        spec = await read_workflow(request)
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

    return app
