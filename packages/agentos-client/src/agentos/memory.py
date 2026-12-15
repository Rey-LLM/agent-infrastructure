"""Private memory and workspace-scoped session state contracts."""

from typing import Annotated, Literal

from pydantic import Field

from agentos.models import StrictInput
from agentos.workflows import ResourceId


class MemoryWrite(StrictInput):
    content: Annotated[str, Field(min_length=1, max_length=4096, pattern=r"\S")]
    source: ResourceId
    indexable: bool = False
    ttl_seconds: Annotated[int, Field(ge=1, le=31536000)] | None = None


class MemoryItem(StrictInput):
    id: ResourceId
    content: str
    source: ResourceId
    revision: int
    updated_at: int
    expires_at: int | None
    indexable: bool
    trust: Literal["untrusted"] = "untrusted"


class MemoryQuery(StrictInput):
    query: Annotated[str, Field(min_length=1, max_length=256, pattern=r"\w")]
    limit: Annotated[int, Field(ge=1, le=20)] = 5
    mode: Literal["lexical", "vector"] = "lexical"


class IndexStatus(StrictInput):
    enabled: bool
    pending: int
    collection: str | None


class MemoryResults(StrictInput):
    mode: Literal["lexical", "vector"]
    items: list[MemoryItem]
    degraded: bool = False


class StatePatch(StrictInput):
    expected_revision: Annotated[int, Field(ge=0, le=2147483646)]
    changes: Annotated[
        dict[
            Literal["topic", "summary", "cursor", "label"],
            Annotated[str, Field(max_length=2048)] | None,
        ],
        Field(min_length=1),
    ]
    merge_disjoint: bool = False


class StateRevision(StrictInput):
    session_id: ResourceId
    revision: int
    event_id: str
    schema_version: Literal[1] = 1
    fields: dict[str, str]
