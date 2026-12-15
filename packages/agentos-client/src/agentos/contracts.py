"""AgentOS v1 public response contracts."""

from typing import Literal

from pydantic import BaseModel


class Problem(BaseModel):
    type: str
    title: str
    status: int
    code: str
    request_id: str


class Liveness(BaseModel):
    status: Literal["live"] = "live"


class Readiness(BaseModel):
    status: Literal["ready"] = "ready"


class WorkspaceView(BaseModel):
    id: str
    name: str
