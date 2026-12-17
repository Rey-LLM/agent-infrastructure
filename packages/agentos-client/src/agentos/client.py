"""Typed zero-server-dependency Python SDK for the AgentOS v1 HTTP API."""

from __future__ import annotations

import asyncio
import http.client
import json
import ssl
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from pydantic import BaseModel, TypeAdapter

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
    WorkflowRevision,
    WorkflowSpec,
    WorkflowSummary,
    WorkflowTemplate,
)


class AgentOSError(RuntimeError):
    """Structured RFC 9457 error raised by AgentOSClient."""

    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        request_id: str | None = None,
    ) -> None:
        super().__init__(f"[{status}] {code}: {title}")
        self.status = status
        self.code = code
        self.title = title
        self.request_id = request_id


class AgentOSClient:
    """Synchronous HTTP client for AgentOS v1 APIs using only the Python stdlib and Pydantic."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8765",
        *,
        token: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("base_url must be a valid http:// or https:// URL")
        if (
            parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError("base_url must not contain credentials, query, or fragment")
        if token is not None:
            if not token or not token.isascii() or not token.isprintable() or " " in token:
                raise ValueError("Invalid bearer credential")
            if parts.scheme == "http" and parts.hostname not in {"127.0.0.1", "::1"}:
                raise ValueError("Bearer credentials require HTTPS outside numeric loopback")
        self._scheme = parts.scheme
        self._host = parts.hostname
        self._port = parts.port or (443 if parts.scheme == "https" else 80)
        self._prefix = parts.path.rstrip("/")
        self._token = token
        self._timeout = timeout

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    @classmethod
    def from_local_profile(
        cls,
        data_dir: Path | None = None,
        *,
        port: int = 8765,
        timeout: float = 10.0,
    ) -> AgentOSClient:
        directory = Path.home() / ".agentos" if data_dir is None else Path(data_dir)
        token = (directory / "local.token").read_text(encoding="ascii").strip()
        return cls(f"http://127.0.0.1:{port}", token=token, timeout=timeout)

    def _connect(self) -> http.client.HTTPConnection:
        if self._scheme == "https":
            return http.client.HTTPSConnection(
                self._host,
                self._port,
                timeout=self._timeout,
                context=ssl.create_default_context(),
            )
        return http.client.HTTPConnection(self._host, self._port, timeout=self._timeout)

    def _request_bytes(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str = "application/json",
        headers: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
    ) -> bytes:
        full_path = self._prefix + path
        if query:
            filtered = {k: v for k, v in query.items() if v is not None}
            if filtered:
                full_path = f"{full_path}?{urlencode(filtered)}"
        req_headers: dict[str, str] = {}
        if self._token:
            req_headers["Authorization"] = f"Bearer {self._token}"
        if body is not None:
            req_headers["Content-Type"] = content_type
        if headers:
            req_headers.update(headers)
        attempts = 2 if method == "GET" else 1
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                with closing(self._connect()) as conn:
                    conn.request(method, full_path, body=body, headers=req_headers)
                    resp = conn.getresponse()
                    raw = resp.read()
                break
            except (ConnectionResetError, http.client.RemoteDisconnected) as exc:
                last_exc = exc
                if attempt + 1 >= attempts:
                    raise
                time.sleep(0.05)
        else:
            assert last_exc is not None
            raise last_exc
        if 300 <= resp.status < 400:
            raise AgentOSError(resp.status, "redirect_denied", "Redirects are not followed")
        if resp.status >= 400:
            try:
                prob = Problem.model_validate_json(raw)
                raise AgentOSError(prob.status, prob.code, prob.title, prob.request_id)
            except AgentOSError:
                raise
            except Exception:
                raise AgentOSError(
                    resp.status, "http_error", resp.reason or "Request failed"
                ) from None
        return raw

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str = "application/json",
        headers: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
    ) -> Any:
        raw = self._request_bytes(
            method, path, body=body, content_type=content_type, headers=headers, query=query
        )
        return json.loads(raw) if raw else None

    def _parse[ModelT: BaseModel](self, model: type[ModelT], raw: bytes) -> ModelT:
        return model.model_validate_json(raw)

    def _parse_list[ModelT: BaseModel](self, model: type[ModelT], raw: bytes) -> list[ModelT]:
        return TypeAdapter(list[model]).validate_json(raw)  # type: ignore[valid-type]

    @staticmethod
    def _encode_json(model: BaseModel | dict[str, Any]) -> bytes:
        if isinstance(model, BaseModel):
            return model.model_dump_json(exclude_none=True).encode("utf-8")
        return json.dumps(model).encode("utf-8")

    # Health & Workspace
    def live(self) -> Liveness:
        return Liveness.model_validate(self._request("GET", "/health/live"))

    def ready(self) -> Readiness:
        return Readiness.model_validate(self._request("GET", "/health/ready"))

    def get_workspace(self, workspace_id: str = "local") -> WorkspaceView:
        return WorkspaceView.model_validate(
            self._request("GET", f"/api/v1/workspaces/{workspace_id}")
        )

    # Workflows
    def list_workflows(self, *, limit: int = 100) -> list[WorkflowSummary]:
        return [
            WorkflowSummary.model_validate(item)
            for item in self._request("GET", "/api/v1/workflows", query={"limit": str(limit)})
        ]

    def validate_workflow(
        self,
        workflow_id: str,
        spec: WorkflowSpec | dict[str, Any] | str,
        *,
        yaml: bool = False,
    ) -> WorkflowRevision:
        raw = spec.encode("utf-8") if isinstance(spec, str) else self._encode_json(spec)
        media = "application/yaml" if yaml else "application/json"
        data = self._request_bytes(
            "POST", f"/api/v1/workflows/{workflow_id}/validate", body=raw, content_type=media
        )
        return self._parse(WorkflowRevision, data)

    def publish_workflow(
        self,
        workflow_id: str,
        spec: WorkflowSpec | dict[str, Any] | str,
        *,
        yaml: bool = False,
    ) -> WorkflowRevision:
        raw = spec.encode("utf-8") if isinstance(spec, str) else self._encode_json(spec)
        media = "application/yaml" if yaml else "application/json"
        data = self._request_bytes(
            "POST", f"/api/v1/workflows/{workflow_id}/revisions", body=raw, content_type=media
        )
        return self._parse(WorkflowRevision, data)

    def get_workflow(self, workflow_id: str, revision: str) -> WorkflowRevision:
        data = self._request_bytes("GET", f"/api/v1/workflows/{workflow_id}/revisions/{revision}")
        return self._parse(WorkflowRevision, data)

    def list_templates(self) -> list[WorkflowTemplate]:
        return self._parse_list(WorkflowTemplate, self._request_bytes("GET", "/api/v1/templates"))

    def export_workflow(self, workflow_id: str, revision: str) -> PortableWorkflowBundle:
        data = self._request_bytes(
            "GET", f"/api/v1/workflows/{workflow_id}/revisions/{revision}/export"
        )
        return self._parse(PortableWorkflowBundle, data)

    def import_workflow(self, bundle: PortableWorkflowBundle | dict[str, Any]) -> WorkflowRevision:
        data = self._request_bytes(
            "POST", "/api/v1/workflows/import", body=self._encode_json(bundle)
        )
        return self._parse(WorkflowRevision, data)

    # Runs
    def submit_run(
        self,
        workflow_id: str,
        revision: str,
        *,
        idempotency_key: str | None = None,
    ) -> RunView:
        key = idempotency_key or uuid4().hex
        req = RunRequest(workflow_id=workflow_id, revision=revision)
        data = self._request(
            "POST",
            "/api/v1/runs",
            body=self._encode_json(req),
            headers={"Idempotency-Key": key},
        )
        return RunView.model_validate(data)

    def list_runs(self, *, limit: int = 50) -> list[RunView]:
        return [
            RunView.model_validate(item)
            for item in self._request("GET", "/api/v1/runs", query={"limit": str(limit)})
        ]

    def get_run(self, run_id: str) -> RunView:
        return RunView.model_validate(self._request("GET", f"/api/v1/runs/{run_id}"))

    def wait_for_run(
        self,
        run_id: str,
        *,
        timeout: float = 30.0,
        poll_interval: float = 0.05,
        stop_on_approval: bool = True,
    ) -> RunView:
        terminal = {"succeeded", "failed", "cancelled"}
        if stop_on_approval:
            terminal.add("waiting_approval")
        deadline = time.monotonic() + timeout
        while True:
            view = self.get_run(run_id)
            if view.status in terminal:
                return view
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Run {run_id} did not reach terminal state within {timeout}s")
            time.sleep(poll_interval)

    def get_run_events(self, run_id: str) -> list[RunEvent]:
        return [
            RunEvent.model_validate(item)
            for item in self._request("GET", f"/api/v1/runs/{run_id}/events")
        ]

    def get_run_steps(self, run_id: str) -> list[StepView]:
        return [
            StepView.model_validate(item)
            for item in self._request("GET", f"/api/v1/runs/{run_id}/steps")
        ]

    def get_run_tools(self, run_id: str) -> list[ToolOperation]:
        return [
            ToolOperation.model_validate(item)
            for item in self._request("GET", f"/api/v1/runs/{run_id}/tools")
        ]

    def cancel_run(self, run_id: str) -> RunView:
        return RunView.model_validate(self._request("POST", f"/api/v1/runs/{run_id}/cancel"))

    # Tools & MCP
    def list_tools(self) -> list[ToolManifest]:
        return [ToolManifest.model_validate(item) for item in self._request("GET", "/api/v1/tools")]

    def list_mcp_servers(self) -> list[McpServerSummary]:
        return [
            McpServerSummary.model_validate(item)
            for item in self._request("GET", "/api/v1/mcp/servers")
        ]

    # Memory & State
    def list_memory(self, *, limit: int = 100) -> list[MemoryItem]:
        return [
            MemoryItem.model_validate(item)
            for item in self._request("GET", "/api/v1/memory", query={"limit": str(limit)})
        ]

    def create_memory(self, write: MemoryWrite | dict[str, Any]) -> MemoryItem:
        return MemoryItem.model_validate(
            self._request("POST", "/api/v1/memory", body=self._encode_json(write))
        )

    def get_memory(self, item_id: str) -> MemoryItem:
        return MemoryItem.model_validate(self._request("GET", f"/api/v1/memory/{item_id}"))

    def update_memory(
        self, item_id: str, expected_revision: int, write: MemoryWrite | dict[str, Any]
    ) -> MemoryItem:
        return MemoryItem.model_validate(
            self._request(
                "PUT",
                f"/api/v1/memory/{item_id}",
                body=self._encode_json(write),
                headers={"If-Match": f'"{expected_revision}"'},
            )
        )

    def search_memory(self, query: MemoryQuery | dict[str, Any]) -> MemoryResults:
        return MemoryResults.model_validate(
            self._request("POST", "/api/v1/memory/search", body=self._encode_json(query))
        )

    def delete_memory(self, item_id: str, expected_revision: int) -> None:
        self._request(
            "DELETE",
            f"/api/v1/memory/{item_id}",
            headers={"If-Match": f'"{expected_revision}"'},
        )

    def memory_index_status(self) -> IndexStatus:
        return IndexStatus.model_validate(self._request("GET", "/api/v1/memory/index/status"))

    def rebuild_memory(self) -> dict[str, str]:
        result: dict[str, str] = self._request("POST", "/api/v1/memory/rebuild")
        return result

    def get_state(self, session_id: str) -> StateRevision:
        return StateRevision.model_validate(self._request("GET", f"/api/v1/state/{session_id}"))

    def get_state_history(self, session_id: str, *, limit: int = 50) -> list[StateRevision]:
        return [
            StateRevision.model_validate(item)
            for item in self._request(
                "GET", f"/api/v1/state/{session_id}/history", query={"limit": str(limit)}
            )
        ]

    def patch_state(self, session_id: str, patch: StatePatch | dict[str, Any]) -> StateRevision:
        return StateRevision.model_validate(
            self._request("PATCH", f"/api/v1/state/{session_id}", body=self._encode_json(patch))
        )

    # Approvals, Artifacts & Sandbox
    def list_approvals(self, status: ApprovalStatus | None = None) -> list[ApprovalRequestView]:
        query: dict[str, str] | None = {"status": str(status)} if status is not None else None
        return [
            ApprovalRequestView.model_validate(item)
            for item in self._request("GET", "/api/v1/approvals", query=query)
        ]

    def get_approval(self, approval_id: str) -> ApprovalRequestView:
        return ApprovalRequestView.model_validate(
            self._request("GET", f"/api/v1/approvals/{approval_id}")
        )

    def decide_approval(
        self,
        approval_id: str,
        decision: Literal["approve", "deny"],
        *,
        reason: str | None = None,
    ) -> ApprovalRequestView:
        body = ApprovalDecision(decision=decision, reason=reason)
        return ApprovalRequestView.model_validate(
            self._request(
                "POST",
                f"/api/v1/approvals/{approval_id}/decision",
                body=self._encode_json(body),
            )
        )

    def list_artifacts(self, run_id: str | None = None) -> list[ArtifactView]:
        query = {"run_id": run_id} if run_id is not None else None
        return [
            ArtifactView.model_validate(item)
            for item in self._request("GET", "/api/v1/artifacts", query=query)
        ]

    def get_artifact(self, artifact_id: str) -> ArtifactView:
        return ArtifactView.model_validate(self._request("GET", f"/api/v1/artifacts/{artifact_id}"))

    def sandbox_status(self) -> SandboxStatus:
        return SandboxStatus.model_validate(self._request("GET", "/api/v1/sandbox/status"))

    def sandbox_policy(self) -> SandboxPolicyView:
        return self._parse(SandboxPolicyView, self._request_bytes("GET", "/api/v1/sandbox/policy"))

    def sandbox_check(self, check: SandboxCheckRequest | dict[str, Any]) -> PolicyDecision:
        return PolicyDecision.model_validate(
            self._request("POST", "/api/v1/sandbox/check", body=self._encode_json(check))
        )

    # Model Gateway
    def model_routes(self) -> list[ModelRoute]:
        return self._parse_list(ModelRoute, self._request_bytes("GET", "/api/v1/models/routes"))

    def model_budget(self) -> BudgetSnapshot:
        return BudgetSnapshot.model_validate(self._request("GET", "/api/v1/models/budget"))

    def model_usage(self, request_id: str) -> list[UsageAttempt]:
        return [
            UsageAttempt.model_validate(item)
            for item in self._request("GET", f"/api/v1/models/usage/{request_id}")
        ]

    def model_generate(self, request: ModelRequest | dict[str, Any]) -> ModelResult:
        return self._parse(
            ModelResult,
            self._request_bytes("POST", "/api/v1/models/generate", body=self._encode_json(request)),
        )

    def model_explain(self, request: ModelRequest | dict[str, Any]) -> RoutingExplanation:
        return self._parse(
            RoutingExplanation,
            self._request_bytes("POST", "/api/v1/models/explain", body=self._encode_json(request)),
        )

    def model_health(self) -> list[ProviderHealthView]:
        return self._parse_list(
            ProviderHealthView, self._request_bytes("GET", "/api/v1/models/health")
        )

    def model_discover(self) -> list[ProviderDiscoveryResult]:
        return self._parse_list(
            ProviderDiscoveryResult, self._request_bytes("POST", "/api/v1/models/discover")
        )

    def model_analytics(self) -> GatewayAnalytics:
        return self._parse(GatewayAnalytics, self._request_bytes("GET", "/api/v1/models/analytics"))

    def model_presets(self) -> list[ProviderPreset]:
        return self._parse_list(
            ProviderPreset, self._request_bytes("GET", "/api/v1/models/presets")
        )

    def estimate_tokens(
        self, request: TokenEstimateRequest | dict[str, Any]
    ) -> TokenEstimateResult:
        return self._parse(
            TokenEstimateResult,
            self._request_bytes("POST", "/api/v1/models/estimate", body=self._encode_json(request)),
        )

    # Evaluations, Tracing & Metrics
    def run_eval_suite(self, suite: EvalSuiteRequest | dict[str, Any]) -> EvalRunView:
        return EvalRunView.model_validate(
            self._request("POST", "/api/v1/evals/runs", body=self._encode_json(suite))
        )

    def list_eval_runs(self) -> list[EvalRunView]:
        return [
            EvalRunView.model_validate(item) for item in self._request("GET", "/api/v1/evals/runs")
        ]

    def get_eval_run(self, eval_id: str) -> EvalRunView:
        return EvalRunView.model_validate(self._request("GET", f"/api/v1/evals/runs/{eval_id}"))

    def compare_evals(self, baseline_id: str, candidate_id: str) -> EvalComparisonView:
        data = self._request(
            "GET",
            "/api/v1/evals/compare",
            query={"baseline": baseline_id, "candidate": candidate_id},
        )
        return EvalComparisonView.model_validate(data)

    def list_traces(
        self, *, run_id: str | None = None, trace_id: str | None = None
    ) -> list[SpanView]:
        query: dict[str, str] = {}
        if run_id is not None:
            query["run_id"] = run_id
        if trace_id is not None:
            query["trace_id"] = trace_id
        return [
            SpanView.model_validate(item)
            for item in self._request("GET", "/api/v1/traces", query=query or None)
        ]

    def export_otlp(self, trace_id: str) -> dict[str, Any]:
        result: dict[str, Any] = self._request("GET", f"/api/v1/traces/{trace_id}/otlp")
        return result

    def get_metrics(self) -> WorkspaceMetrics:
        return WorkspaceMetrics.model_validate(self._request("GET", "/api/v1/metrics"))

    # Checkpoints, Replay & Schedules
    def list_checkpoints(self, run_id: str) -> list[CheckpointView]:
        return [
            CheckpointView.model_validate(item)
            for item in self._request("GET", f"/api/v1/runs/{run_id}/checkpoints")
        ]

    def replay_run(self, run_id: str) -> ReplayResult:
        return ReplayResult.model_validate(self._request("POST", f"/api/v1/runs/{run_id}/replay"))

    def diagnose_run(self, run_id: str) -> RunDiagnosis:
        return self._parse(
            RunDiagnosis, self._request_bytes("GET", f"/api/v1/runs/{run_id}/diagnosis")
        )

    def export_flight_recorder(self, run_id: str) -> FlightRecorderBundle:
        return self._parse(
            FlightRecorderBundle,
            self._request_bytes("GET", f"/api/v1/runs/{run_id}/flight-recorder"),
        )

    def fork_checkpoint(self, checkpoint_id: str, *, idempotency_key: str | None = None) -> RunView:
        key = idempotency_key or uuid4().hex
        return RunView.model_validate(
            self._request(
                "POST",
                f"/api/v1/checkpoints/{checkpoint_id}/fork",
                headers={"Idempotency-Key": key},
            )
        )

    def create_schedule(self, schedule: ScheduleCreate | dict[str, Any]) -> ScheduleView:
        return ScheduleView.model_validate(
            self._request("POST", "/api/v1/schedules", body=self._encode_json(schedule))
        )

    def list_schedules(self) -> list[ScheduleView]:
        return [
            ScheduleView.model_validate(item) for item in self._request("GET", "/api/v1/schedules")
        ]

    def get_schedule(self, schedule_id: str) -> ScheduleView:
        return ScheduleView.model_validate(self._request("GET", f"/api/v1/schedules/{schedule_id}"))

    def pause_schedule(self, schedule_id: str) -> ScheduleView:
        return ScheduleView.model_validate(
            self._request("POST", f"/api/v1/schedules/{schedule_id}/pause")
        )

    def resume_schedule(self, schedule_id: str) -> ScheduleView:
        return ScheduleView.model_validate(
            self._request("POST", f"/api/v1/schedules/{schedule_id}/resume")
        )

    def cancel_schedule(self, schedule_id: str) -> ScheduleView:
        return ScheduleView.model_validate(
            self._request("POST", f"/api/v1/schedules/{schedule_id}/cancel")
        )

    def trigger_schedule(self, schedule_id: str) -> RunView:
        return RunView.model_validate(
            self._request("POST", f"/api/v1/schedules/{schedule_id}/trigger")
        )

    # Agent Studio
    def validate_agent(self, agent_id: str, spec: AgentSpec | dict[str, Any]) -> AgentRevision:
        data = self._request_bytes(
            "POST", f"/api/v1/agents/{agent_id}/validate", body=self._encode_json(spec)
        )
        return self._parse(AgentRevision, data)

    def publish_agent(self, agent_id: str, spec: AgentSpec | dict[str, Any]) -> AgentRevision:
        data = self._request_bytes(
            "POST", f"/api/v1/agents/{agent_id}/revisions", body=self._encode_json(spec)
        )
        return self._parse(AgentRevision, data)

    def list_agents(self, *, latest_only: bool = True, limit: int = 100) -> list[AgentSummary]:
        data = self._request_bytes(
            "GET",
            "/api/v1/agents",
            query={"latest_only": str(latest_only).lower(), "limit": str(limit)},
        )
        return self._parse_list(AgentSummary, data)

    def list_agent_revisions(self, agent_id: str) -> list[AgentRevision]:
        data = self._request_bytes("GET", f"/api/v1/agents/{agent_id}/revisions")
        return self._parse_list(AgentRevision, data)

    def get_agent(self, agent_id: str, revision: str) -> AgentRevision:
        data = self._request_bytes("GET", f"/api/v1/agents/{agent_id}/revisions/{revision}")
        return self._parse(AgentRevision, data)

    def duplicate_agent(
        self,
        agent_id: str,
        new_agent_id: str,
        *,
        new_name: str | None = None,
        revision: str | None = None,
    ) -> AgentRevision:
        req = AgentDuplicateRequest(new_agent_id=new_agent_id, new_name=new_name)
        query = {"revision": revision} if revision is not None else None
        data = self._request_bytes(
            "POST",
            f"/api/v1/agents/{agent_id}/duplicate",
            body=self._encode_json(req),
            query=query,
        )
        return self._parse(AgentRevision, data)

    def export_agent(self, agent_id: str, revision: str) -> PortableAgentBundle:
        data = self._request_bytes("GET", f"/api/v1/agents/{agent_id}/revisions/{revision}/export")
        return self._parse(PortableAgentBundle, data)

    def import_agent(self, bundle: PortableAgentBundle | dict[str, Any]) -> AgentRevision:
        data = self._request_bytes("POST", "/api/v1/agents/import", body=self._encode_json(bundle))
        return self._parse(AgentRevision, data)

    def get_agent_card(self, agent_id: str, revision: str) -> A2AAgentCard:
        data = self._request_bytes(
            "GET", f"/api/v1/agents/{agent_id}/revisions/{revision}/agent-card"
        )
        return self._parse(A2AAgentCard, data)

    def preview_agent_workflow(self, agent_id: str, revision: str) -> WorkflowSpec:
        data = self._request_bytes(
            "POST", f"/api/v1/agents/{agent_id}/revisions/{revision}/workflow-preview"
        )
        return self._parse(WorkflowSpec, data)

    def run_agent(
        self,
        agent_id: str,
        request: PlaygroundTurnRequest | dict[str, Any],
        *,
        revision: str | None = None,
    ) -> PlaygroundTurnView:
        query = {"revision": revision} if revision is not None else None
        data = self._request_bytes(
            "POST",
            f"/api/v1/agents/{agent_id}/run",
            body=self._encode_json(request),
            query=query,
        )
        return self._parse(PlaygroundTurnView, data)

    # Agent Playground
    def create_playground_session(
        self, request: PlaygroundSessionCreate | dict[str, Any]
    ) -> PlaygroundSessionView:
        data = self._request_bytes(
            "POST", "/api/v1/playground/sessions", body=self._encode_json(request)
        )
        return self._parse(PlaygroundSessionView, data)

    def list_playground_sessions(self, *, limit: int = 50) -> list[PlaygroundSessionView]:
        data = self._request_bytes(
            "GET", "/api/v1/playground/sessions", query={"limit": str(limit)}
        )
        return self._parse_list(PlaygroundSessionView, data)

    def get_playground_session(self, session_id: str) -> PlaygroundSessionDetail:
        data = self._request_bytes("GET", f"/api/v1/playground/sessions/{session_id}")
        return self._parse(PlaygroundSessionDetail, data)

    def send_playground_turn(
        self, session_id: str, request: PlaygroundTurnRequest | dict[str, Any]
    ) -> PlaygroundTurnView:
        data = self._request_bytes(
            "POST",
            f"/api/v1/playground/sessions/{session_id}/turns",
            body=self._encode_json(request),
        )
        return self._parse(PlaygroundTurnView, data)

    def stream_playground_turn(
        self, session_id: str, request: PlaygroundTurnRequest | dict[str, Any]
    ) -> Iterator[PlaygroundStreamEvent]:
        body = self._encode_json(request)
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        with closing(self._connect()) as conn:
            conn.request(
                "POST",
                f"{self._prefix}/api/v1/playground/sessions/{session_id}/turns/stream",
                body=body,
                headers=headers,
            )
            resp = conn.getresponse()
            if 300 <= resp.status < 400:
                raise AgentOSError(resp.status, "redirect_denied", "Redirects are not followed")
            if resp.status >= 400:
                raw = resp.read()
                try:
                    prob = Problem.model_validate_json(raw)
                    raise AgentOSError(prob.status, prob.code, prob.title, prob.request_id)
                except AgentOSError:
                    raise
                except Exception:
                    raise AgentOSError(
                        resp.status, "http_error", resp.reason or "Request failed"
                    ) from None
            while True:
                line = resp.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if text.startswith("data: "):
                    yield PlaygroundStreamEvent.model_validate_json(text[6:])

    def cancel_playground_turn(self, turn_id: str) -> PlaygroundTurnView:
        data = self._request_bytes("POST", f"/api/v1/playground/turns/{turn_id}/cancel")
        return self._parse(PlaygroundTurnView, data)

    def retry_playground_turn(self, turn_id: str) -> PlaygroundTurnView:
        data = self._request_bytes("POST", f"/api/v1/playground/turns/{turn_id}/retry")
        return self._parse(PlaygroundTurnView, data)

    def approve_playground_turn(
        self,
        turn_id: str,
        decision: Literal["approve", "deny"],
        *,
        reason: str | None = None,
    ) -> PlaygroundTurnView:
        body = PlaygroundApprovalRequest(decision=decision, reason=reason)
        data = self._request_bytes(
            "POST",
            f"/api/v1/playground/turns/{turn_id}/approve",
            body=self._encode_json(body),
        )
        return self._parse(PlaygroundTurnView, data)

    def export_playground_report(self, session_id: str) -> PlaygroundReport:
        data = self._request_bytes("GET", f"/api/v1/playground/sessions/{session_id}/report")
        return self._parse(PlaygroundReport, data)

    # Multi-Agent Teams
    def validate_team(self, team_id: str, spec: TeamSpec | dict[str, Any]) -> TeamRevision:
        data = self._request_bytes(
            "POST", f"/api/v1/teams/{team_id}/validate", body=self._encode_json(spec)
        )
        return self._parse(TeamRevision, data)

    def publish_team(self, team_id: str, spec: TeamSpec | dict[str, Any]) -> TeamRevision:
        data = self._request_bytes(
            "POST", f"/api/v1/teams/{team_id}/revisions", body=self._encode_json(spec)
        )
        return self._parse(TeamRevision, data)

    def list_teams(self, *, limit: int = 100) -> list[TeamSummary]:
        data = self._request_bytes("GET", "/api/v1/teams", query={"limit": str(limit)})
        return self._parse_list(TeamSummary, data)

    def get_team(self, team_id: str, revision: str) -> TeamRevision:
        data = self._request_bytes("GET", f"/api/v1/teams/{team_id}/revisions/{revision}")
        return self._parse(TeamRevision, data)

    def run_team(
        self,
        request: TeamRunRequest | dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> TeamRunView:
        key = idempotency_key or uuid4().hex
        data = self._request_bytes(
            "POST",
            "/api/v1/team-runs",
            body=self._encode_json(request),
            headers={"Idempotency-Key": key},
        )
        return self._parse(TeamRunView, data)

    def list_team_runs(self, *, limit: int = 50) -> list[TeamRunView]:
        data = self._request_bytes("GET", "/api/v1/team-runs", query={"limit": str(limit)})
        return self._parse_list(TeamRunView, data)

    def get_team_run(self, run_id: str) -> TeamRunView:
        data = self._request_bytes("GET", f"/api/v1/team-runs/{run_id}")
        return self._parse(TeamRunView, data)

    def cancel_team_run(self, run_id: str) -> TeamRunView:
        data = self._request_bytes("POST", f"/api/v1/team-runs/{run_id}/cancel")
        return self._parse(TeamRunView, data)

    def approve_team_run(
        self,
        run_id: str,
        decision: Literal["approve", "deny"],
        *,
        reason: str | None = None,
    ) -> TeamRunView:
        body = TeamApprovalDecision(decision=decision, reason=reason)
        data = self._request_bytes(
            "POST", f"/api/v1/team-runs/{run_id}/approve", body=self._encode_json(body)
        )
        return self._parse(TeamRunView, data)

    def resume_team_run(self, run_id: str) -> TeamRunView:
        data = self._request_bytes("POST", f"/api/v1/team-runs/{run_id}/resume")
        return self._parse(TeamRunView, data)

    # Agent Templates
    def list_agent_templates(self) -> list[AgentTemplateView]:
        data = self._request_bytes("GET", "/api/v1/agent-templates")
        return self._parse_list(AgentTemplateView, data)

    def instantiate_agent_template(
        self,
        template_id: str,
        request: AgentTemplateInstantiateRequest | dict[str, Any] | None = None,
    ) -> AgentTemplateInstantiateResult:
        payload = request if request is not None else AgentTemplateInstantiateRequest()
        data = self._request_bytes(
            "POST",
            f"/api/v1/agent-templates/{template_id}/instantiate",
            body=self._encode_json(payload),
        )
        return self._parse(AgentTemplateInstantiateResult, data)

    # Model Arena
    def run_arena(self, request: ArenaRunRequest | dict[str, Any]) -> ArenaRunView:
        data = self._request_bytes("POST", "/api/v1/arena/runs", body=self._encode_json(request))
        return self._parse(ArenaRunView, data)

    def list_arena_runs(self, *, limit: int = 50) -> list[ArenaRunView]:
        data = self._request_bytes("GET", "/api/v1/arena/runs", query={"limit": str(limit)})
        return self._parse_list(ArenaRunView, data)

    def get_arena_run(self, arena_id: str) -> ArenaRunView:
        data = self._request_bytes("GET", f"/api/v1/arena/runs/{arena_id}")
        return self._parse(ArenaRunView, data)


class AsyncAgentOSClient:
    """Async facade over AgentOSClient with full API parity and zero extra runtime dependencies."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8765",
        *,
        token: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._sync = AgentOSClient(base_url, token=token, timeout=timeout)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    @classmethod
    def from_local_profile(
        cls,
        data_dir: Path | None = None,
        *,
        port: int = 8765,
        timeout: float = 10.0,
    ) -> AsyncAgentOSClient:
        sync = AgentOSClient.from_local_profile(data_dir, port=port, timeout=timeout)
        instance = cls.__new__(cls)
        instance._sync = sync
        return instance

    async def live(self) -> Liveness:
        return await asyncio.to_thread(self._sync.live)

    async def ready(self) -> Readiness:
        return await asyncio.to_thread(self._sync.ready)

    async def get_workspace(self, workspace_id: str = "local") -> WorkspaceView:
        return await asyncio.to_thread(self._sync.get_workspace, workspace_id)

    async def list_workflows(self, *, limit: int = 100) -> list[WorkflowSummary]:
        return await asyncio.to_thread(self._sync.list_workflows, limit=limit)

    async def validate_workflow(
        self, workflow_id: str, spec: WorkflowSpec | dict[str, Any] | str, *, yaml: bool = False
    ) -> WorkflowRevision:
        return await asyncio.to_thread(self._sync.validate_workflow, workflow_id, spec, yaml=yaml)

    async def publish_workflow(
        self, workflow_id: str, spec: WorkflowSpec | dict[str, Any] | str, *, yaml: bool = False
    ) -> WorkflowRevision:
        return await asyncio.to_thread(self._sync.publish_workflow, workflow_id, spec, yaml=yaml)

    async def get_workflow(self, workflow_id: str, revision: str) -> WorkflowRevision:
        return await asyncio.to_thread(self._sync.get_workflow, workflow_id, revision)

    async def submit_run(
        self, workflow_id: str, revision: str, *, idempotency_key: str | None = None
    ) -> RunView:
        return await asyncio.to_thread(
            self._sync.submit_run, workflow_id, revision, idempotency_key=idempotency_key
        )

    async def list_runs(self, *, limit: int = 50) -> list[RunView]:
        return await asyncio.to_thread(self._sync.list_runs, limit=limit)

    async def get_run(self, run_id: str) -> RunView:
        return await asyncio.to_thread(self._sync.get_run, run_id)

    async def wait_for_run(
        self,
        run_id: str,
        *,
        max_wait_seconds: float = 30.0,
        poll_interval: float = 0.05,
        stop_on_approval: bool = True,
    ) -> RunView:
        return await asyncio.to_thread(
            self._sync.wait_for_run,
            run_id,
            timeout=max_wait_seconds,
            poll_interval=poll_interval,
            stop_on_approval=stop_on_approval,
        )

    async def get_run_events(self, run_id: str) -> list[RunEvent]:
        return await asyncio.to_thread(self._sync.get_run_events, run_id)

    async def get_run_steps(self, run_id: str) -> list[StepView]:
        return await asyncio.to_thread(self._sync.get_run_steps, run_id)

    async def get_run_tools(self, run_id: str) -> list[ToolOperation]:
        return await asyncio.to_thread(self._sync.get_run_tools, run_id)

    async def cancel_run(self, run_id: str) -> RunView:
        return await asyncio.to_thread(self._sync.cancel_run, run_id)

    async def list_tools(self) -> list[ToolManifest]:
        return await asyncio.to_thread(self._sync.list_tools)

    async def list_mcp_servers(self) -> list[McpServerSummary]:
        return await asyncio.to_thread(self._sync.list_mcp_servers)

    async def list_memory(self, *, limit: int = 100) -> list[MemoryItem]:
        return await asyncio.to_thread(self._sync.list_memory, limit=limit)

    async def create_memory(self, write: MemoryWrite | dict[str, Any]) -> MemoryItem:
        return await asyncio.to_thread(self._sync.create_memory, write)

    async def search_memory(self, query: MemoryQuery | dict[str, Any]) -> MemoryResults:
        return await asyncio.to_thread(self._sync.search_memory, query)

    async def get_state(self, session_id: str) -> StateRevision:
        return await asyncio.to_thread(self._sync.get_state, session_id)

    async def get_state_history(self, session_id: str, *, limit: int = 50) -> list[StateRevision]:
        return await asyncio.to_thread(self._sync.get_state_history, session_id, limit=limit)

    async def patch_state(
        self, session_id: str, patch: StatePatch | dict[str, Any]
    ) -> StateRevision:
        return await asyncio.to_thread(self._sync.patch_state, session_id, patch)

    async def list_approvals(
        self, status: ApprovalStatus | None = None
    ) -> list[ApprovalRequestView]:
        return await asyncio.to_thread(self._sync.list_approvals, status)

    async def decide_approval(
        self, approval_id: str, decision: Literal["approve", "deny"], *, reason: str | None = None
    ) -> ApprovalRequestView:
        return await asyncio.to_thread(
            self._sync.decide_approval, approval_id, decision, reason=reason
        )

    async def list_artifacts(self, run_id: str | None = None) -> list[ArtifactView]:
        return await asyncio.to_thread(self._sync.list_artifacts, run_id)

    async def get_artifact(self, artifact_id: str) -> ArtifactView:
        return await asyncio.to_thread(self._sync.get_artifact, artifact_id)

    async def sandbox_status(self) -> SandboxStatus:
        return await asyncio.to_thread(self._sync.sandbox_status)

    async def sandbox_policy(self) -> SandboxPolicyView:
        return await asyncio.to_thread(self._sync.sandbox_policy)

    async def sandbox_check(self, check: SandboxCheckRequest | dict[str, Any]) -> PolicyDecision:
        return await asyncio.to_thread(self._sync.sandbox_check, check)

    async def run_eval_suite(self, suite: EvalSuiteRequest | dict[str, Any]) -> EvalRunView:
        return await asyncio.to_thread(self._sync.run_eval_suite, suite)

    async def list_eval_runs(self) -> list[EvalRunView]:
        return await asyncio.to_thread(self._sync.list_eval_runs)

    async def compare_evals(self, baseline_id: str, candidate_id: str) -> EvalComparisonView:
        return await asyncio.to_thread(self._sync.compare_evals, baseline_id, candidate_id)

    async def list_traces(
        self, *, run_id: str | None = None, trace_id: str | None = None
    ) -> list[SpanView]:
        return await asyncio.to_thread(self._sync.list_traces, run_id=run_id, trace_id=trace_id)

    async def export_otlp(self, trace_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync.export_otlp, trace_id)

    async def get_metrics(self) -> WorkspaceMetrics:
        return await asyncio.to_thread(self._sync.get_metrics)

    async def list_checkpoints(self, run_id: str) -> list[CheckpointView]:
        return await asyncio.to_thread(self._sync.list_checkpoints, run_id)

    async def replay_run(self, run_id: str) -> ReplayResult:
        return await asyncio.to_thread(self._sync.replay_run, run_id)

    async def fork_checkpoint(
        self, checkpoint_id: str, *, idempotency_key: str | None = None
    ) -> RunView:
        return await asyncio.to_thread(
            self._sync.fork_checkpoint, checkpoint_id, idempotency_key=idempotency_key
        )

    async def create_schedule(self, schedule: ScheduleCreate | dict[str, Any]) -> ScheduleView:
        return await asyncio.to_thread(self._sync.create_schedule, schedule)

    async def list_schedules(self) -> list[ScheduleView]:
        return await asyncio.to_thread(self._sync.list_schedules)

    async def trigger_schedule(self, schedule_id: str) -> RunView:
        return await asyncio.to_thread(self._sync.trigger_schedule, schedule_id)

    async def model_routes(self) -> list[ModelRoute]:
        return await asyncio.to_thread(self._sync.model_routes)

    async def model_budget(self) -> BudgetSnapshot:
        return await asyncio.to_thread(self._sync.model_budget)

    async def model_explain(self, request: ModelRequest | dict[str, Any]) -> RoutingExplanation:
        return await asyncio.to_thread(self._sync.model_explain, request)

    async def model_health(self) -> list[ProviderHealthView]:
        return await asyncio.to_thread(self._sync.model_health)

    async def model_discover(self) -> list[ProviderDiscoveryResult]:
        return await asyncio.to_thread(self._sync.model_discover)

    async def model_analytics(self) -> GatewayAnalytics:
        return await asyncio.to_thread(self._sync.model_analytics)

    async def model_presets(self) -> list[ProviderPreset]:
        return await asyncio.to_thread(self._sync.model_presets)

    async def estimate_tokens(
        self, request: TokenEstimateRequest | dict[str, Any]
    ) -> TokenEstimateResult:
        return await asyncio.to_thread(self._sync.estimate_tokens, request)

    async def list_templates(self) -> list[WorkflowTemplate]:
        return await asyncio.to_thread(self._sync.list_templates)

    async def export_workflow(self, workflow_id: str, revision: str) -> PortableWorkflowBundle:
        return await asyncio.to_thread(self._sync.export_workflow, workflow_id, revision)

    async def import_workflow(
        self, bundle: PortableWorkflowBundle | dict[str, Any]
    ) -> WorkflowRevision:
        return await asyncio.to_thread(self._sync.import_workflow, bundle)

    async def diagnose_run(self, run_id: str) -> RunDiagnosis:
        return await asyncio.to_thread(self._sync.diagnose_run, run_id)

    async def export_flight_recorder(self, run_id: str) -> FlightRecorderBundle:
        return await asyncio.to_thread(self._sync.export_flight_recorder, run_id)

    async def validate_agent(
        self, agent_id: str, spec: AgentSpec | dict[str, Any]
    ) -> AgentRevision:
        return await asyncio.to_thread(self._sync.validate_agent, agent_id, spec)

    async def publish_agent(self, agent_id: str, spec: AgentSpec | dict[str, Any]) -> AgentRevision:
        return await asyncio.to_thread(self._sync.publish_agent, agent_id, spec)

    async def list_agents(
        self, *, latest_only: bool = True, limit: int = 100
    ) -> list[AgentSummary]:
        return await asyncio.to_thread(self._sync.list_agents, latest_only=latest_only, limit=limit)

    async def list_agent_revisions(self, agent_id: str) -> list[AgentRevision]:
        return await asyncio.to_thread(self._sync.list_agent_revisions, agent_id)

    async def get_agent(self, agent_id: str, revision: str) -> AgentRevision:
        return await asyncio.to_thread(self._sync.get_agent, agent_id, revision)

    async def duplicate_agent(
        self,
        agent_id: str,
        new_agent_id: str,
        *,
        new_name: str | None = None,
        revision: str | None = None,
    ) -> AgentRevision:
        return await asyncio.to_thread(
            self._sync.duplicate_agent,
            agent_id,
            new_agent_id,
            new_name=new_name,
            revision=revision,
        )

    async def export_agent(self, agent_id: str, revision: str) -> PortableAgentBundle:
        return await asyncio.to_thread(self._sync.export_agent, agent_id, revision)

    async def import_agent(self, bundle: PortableAgentBundle | dict[str, Any]) -> AgentRevision:
        return await asyncio.to_thread(self._sync.import_agent, bundle)

    async def get_agent_card(self, agent_id: str, revision: str) -> A2AAgentCard:
        return await asyncio.to_thread(self._sync.get_agent_card, agent_id, revision)

    async def preview_agent_workflow(self, agent_id: str, revision: str) -> WorkflowSpec:
        return await asyncio.to_thread(self._sync.preview_agent_workflow, agent_id, revision)

    async def run_agent(
        self,
        agent_id: str,
        request: PlaygroundTurnRequest | dict[str, Any],
        *,
        revision: str | None = None,
    ) -> PlaygroundTurnView:
        return await asyncio.to_thread(self._sync.run_agent, agent_id, request, revision=revision)

    async def create_playground_session(
        self, request: PlaygroundSessionCreate | dict[str, Any]
    ) -> PlaygroundSessionView:
        return await asyncio.to_thread(self._sync.create_playground_session, request)

    async def list_playground_sessions(self, *, limit: int = 50) -> list[PlaygroundSessionView]:
        return await asyncio.to_thread(self._sync.list_playground_sessions, limit=limit)

    async def get_playground_session(self, session_id: str) -> PlaygroundSessionDetail:
        return await asyncio.to_thread(self._sync.get_playground_session, session_id)

    async def send_playground_turn(
        self, session_id: str, request: PlaygroundTurnRequest | dict[str, Any]
    ) -> PlaygroundTurnView:
        return await asyncio.to_thread(self._sync.send_playground_turn, session_id, request)

    async def cancel_playground_turn(self, turn_id: str) -> PlaygroundTurnView:
        return await asyncio.to_thread(self._sync.cancel_playground_turn, turn_id)

    async def retry_playground_turn(self, turn_id: str) -> PlaygroundTurnView:
        return await asyncio.to_thread(self._sync.retry_playground_turn, turn_id)

    async def approve_playground_turn(
        self,
        turn_id: str,
        decision: Literal["approve", "deny"],
        *,
        reason: str | None = None,
    ) -> PlaygroundTurnView:
        return await asyncio.to_thread(
            self._sync.approve_playground_turn, turn_id, decision, reason=reason
        )

    async def export_playground_report(self, session_id: str) -> PlaygroundReport:
        return await asyncio.to_thread(self._sync.export_playground_report, session_id)

    async def validate_team(self, team_id: str, spec: TeamSpec | dict[str, Any]) -> TeamRevision:
        return await asyncio.to_thread(self._sync.validate_team, team_id, spec)

    async def publish_team(self, team_id: str, spec: TeamSpec | dict[str, Any]) -> TeamRevision:
        return await asyncio.to_thread(self._sync.publish_team, team_id, spec)

    async def list_teams(self, *, limit: int = 100) -> list[TeamSummary]:
        return await asyncio.to_thread(self._sync.list_teams, limit=limit)

    async def get_team(self, team_id: str, revision: str) -> TeamRevision:
        return await asyncio.to_thread(self._sync.get_team, team_id, revision)

    async def run_team(
        self, request: TeamRunRequest | dict[str, Any], *, idempotency_key: str | None = None
    ) -> TeamRunView:
        return await asyncio.to_thread(
            self._sync.run_team, request, idempotency_key=idempotency_key
        )

    async def list_team_runs(self, *, limit: int = 50) -> list[TeamRunView]:
        return await asyncio.to_thread(self._sync.list_team_runs, limit=limit)

    async def get_team_run(self, run_id: str) -> TeamRunView:
        return await asyncio.to_thread(self._sync.get_team_run, run_id)

    async def cancel_team_run(self, run_id: str) -> TeamRunView:
        return await asyncio.to_thread(self._sync.cancel_team_run, run_id)

    async def approve_team_run(
        self, run_id: str, decision: Literal["approve", "deny"], *, reason: str | None = None
    ) -> TeamRunView:
        return await asyncio.to_thread(self._sync.approve_team_run, run_id, decision, reason=reason)

    async def resume_team_run(self, run_id: str) -> TeamRunView:
        return await asyncio.to_thread(self._sync.resume_team_run, run_id)

    async def list_agent_templates(self) -> list[AgentTemplateView]:
        return await asyncio.to_thread(self._sync.list_agent_templates)

    async def instantiate_agent_template(
        self,
        template_id: str,
        request: AgentTemplateInstantiateRequest | dict[str, Any] | None = None,
    ) -> AgentTemplateInstantiateResult:
        return await asyncio.to_thread(self._sync.instantiate_agent_template, template_id, request)

    async def run_arena(self, request: ArenaRunRequest | dict[str, Any]) -> ArenaRunView:
        return await asyncio.to_thread(self._sync.run_arena, request)

    async def list_arena_runs(self, *, limit: int = 50) -> list[ArenaRunView]:
        return await asyncio.to_thread(self._sync.list_arena_runs, limit=limit)

    async def get_arena_run(self, arena_id: str) -> ArenaRunView:
        return await asyncio.to_thread(self._sync.get_arena_run, arena_id)
