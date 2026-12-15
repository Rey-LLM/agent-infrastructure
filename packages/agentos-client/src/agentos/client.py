"""Typed zero-server-dependency Python SDK for the AgentOS v1 HTTP API."""

from __future__ import annotations

import asyncio
import http.client
import json
import ssl
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from pydantic import BaseModel, TypeAdapter

from agentos.contracts import Liveness, Problem, Readiness, WorkspaceView
from agentos.memory import (
    MemoryItem,
    MemoryQuery,
    MemoryResults,
    MemoryWrite,
    StatePatch,
    StateRevision,
)
from agentos.observability import (
    EvalComparisonView,
    EvalRunView,
    EvalSuiteRequest,
    SpanView,
    WorkspaceMetrics,
)
from agentos.recovery import CheckpointView, ReplayResult, ScheduleCreate, ScheduleView
from agentos.runs import RunEvent, RunRequest, RunView, StepView
from agentos.security import (
    ApprovalDecision,
    ApprovalRequestView,
    ApprovalStatus,
    ArtifactView,
    SandboxStatus,
)
from agentos.tools import ToolManifest, ToolOperation
from agentos.workflows import WorkflowRevision, WorkflowSpec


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
        self._scheme = parts.scheme
        self._host = parts.hostname
        self._port = parts.port or (443 if parts.scheme == "https" else 80)
        self._prefix = parts.path.rstrip("/")
        self._token = token
        self._timeout = timeout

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
        with closing(self._connect()) as conn:
            conn.request(method, full_path, body=body, headers=req_headers)
            resp = conn.getresponse()
            raw = resp.read()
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

    # Tools
    def list_tools(self) -> list[ToolManifest]:
        return [ToolManifest.model_validate(item) for item in self._request("GET", "/api/v1/tools")]

    # Memory & State
    def create_memory(self, write: MemoryWrite | dict[str, Any]) -> MemoryItem:
        return MemoryItem.model_validate(
            self._request("POST", "/api/v1/memory", body=self._encode_json(write))
        )

    def get_memory(self, item_id: str) -> MemoryItem:
        return MemoryItem.model_validate(self._request("GET", f"/api/v1/memory/{item_id}"))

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

    def get_state(self, session_id: str) -> StateRevision:
        return StateRevision.model_validate(self._request("GET", f"/api/v1/state/{session_id}"))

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


class AsyncAgentOSClient:
    """Async facade over AgentOSClient with zero extra runtime dependencies."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8765",
        *,
        token: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._sync = AgentOSClient(base_url, token=token, timeout=timeout)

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

    async def ready(self) -> Readiness:
        return await asyncio.to_thread(self._sync.ready)

    async def publish_workflow(
        self,
        workflow_id: str,
        spec: WorkflowSpec | dict[str, Any] | str,
        *,
        yaml: bool = False,
    ) -> WorkflowRevision:
        return await asyncio.to_thread(self._sync.publish_workflow, workflow_id, spec, yaml=yaml)

    async def submit_run(
        self,
        workflow_id: str,
        revision: str,
        *,
        idempotency_key: str | None = None,
    ) -> RunView:
        return await asyncio.to_thread(
            self._sync.submit_run, workflow_id, revision, idempotency_key=idempotency_key
        )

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

    async def replay_run(self, run_id: str) -> ReplayResult:
        return await asyncio.to_thread(self._sync.replay_run, run_id)

    async def get_metrics(self) -> WorkspaceMetrics:
        return await asyncio.to_thread(self._sync.get_metrics)

    async def list_approvals(
        self, status: ApprovalStatus | None = None
    ) -> list[ApprovalRequestView]:
        return await asyncio.to_thread(self._sync.list_approvals, status)

    async def decide_approval(
        self,
        approval_id: str,
        decision: Literal["approve", "deny"],
        *,
        reason: str | None = None,
    ) -> ApprovalRequestView:
        return await asyncio.to_thread(
            self._sync.decide_approval, approval_id, decision, reason=reason
        )
