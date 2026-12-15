"""Emit allowlisted diagnostic records without raw arguments or exceptions."""

import json
import sys
from typing import Literal


def emit(
    event: Literal["server_starting", "request_failed", "database_unavailable", "schedule_paused"],
    *,
    request_id: str | None = None,
    port: int | None = None,
) -> None:
    fields: dict[str, str | int] = {"event": event}
    if request_id is not None:
        fields["request_id"] = request_id
    if port is not None:
        fields["port"] = port
    print(json.dumps(fields), file=sys.stderr, flush=True)
