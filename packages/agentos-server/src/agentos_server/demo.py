"""Exercise the offline release review over a private loopback listener."""

import asyncio
import json
import socket
import time
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from importlib.resources import files
from uuid import uuid4

from agentos.runs import RunEvent, RunRequest, RunView
from agentos.workflows import WorkflowRevision
from uvicorn import Server

from agentos_server.profile import LOCAL_BIND, LocalProfileError


def _exchange(port: int, token: bytes) -> tuple[RunView, list[RunEvent]]:
    headers = {
        "Authorization": f"Bearer {token.decode('ascii')}",
        "Content-Type": "application/json",
    }
    with closing(HTTPConnection(LOCAL_BIND, port, timeout=3)) as client:

        def send(method: str, path: str, body: bytes | str | None = None) -> bytes:
            client.request(method, path, body=body, headers=headers)
            response = client.getresponse()
            content = response.read(128 * 1024)
            if response.status not in {200, 201, 202}:
                raise LocalProfileError(f"The local demo API returned HTTP {response.status}.")
            return content

        example = files("agentos_server").joinpath("examples/release_review.json").read_bytes()
        revision = WorkflowRevision.model_validate_json(
            send("POST", "/api/v1/workflows/release-review/revisions", example)
        )
        headers["Idempotency-Key"] = uuid4().hex
        submission = RunRequest(workflow_id=revision.workflow_id, revision=revision.revision)
        view = RunView.model_validate_json(
            send("POST", "/api/v1/runs", submission.model_dump_json())
        )
        deadline = time.monotonic() + 5
        while view.status in {"queued", "running"} and time.monotonic() < deadline:
            time.sleep(0.05)
            view = RunView.model_validate_json(send("GET", f"/api/v1/runs/{view.id}"))
        if view.status != "succeeded" or view.result is None:
            raise LocalProfileError(f"The fixture run ended with status {view.status}.")
        events = [
            RunEvent.model_validate(event)
            for event in json.loads(send("GET", f"/api/v1/runs/{view.id}/events"))
        ]
        return view, events


async def run_demo(
    server: Server, listener: socket.socket, token: bytes
) -> tuple[RunView, list[RunEvent]]:
    port = listener.getsockname()[1]
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        async with asyncio.timeout(5):
            while not server.started:
                if task.done():
                    await task
                    raise LocalProfileError("The local demo API failed to start.")
                await asyncio.sleep(0.01)
        return await asyncio.to_thread(_exchange, port, token)
    except (OSError, HTTPException, ValueError):
        raise LocalProfileError("The local demo did not return a valid fixture result.") from None
    finally:
        server.should_exit = True
        await task
