"""Verify the installed example through a disposable local profile."""

import http.client
import json
import os
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

CLI = Path(sys.executable).with_name("agentos.exe" if os.name == "nt" else "agentos")


@contextmanager
def serve(profile, *flags):
    log = profile / "verification.log"
    with log.open("w") as stream:
        child = subprocess.Popen(
            [CLI, "serve", "--port", "0", "--data-dir", profile, *flags],
            stdout=stream,
            stderr=stream,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    raise RuntimeError("Server startup failed. Verify package and approval.")
                for line in log.read_text().splitlines():
                    if line.startswith('{"event": "server_starting"'):
                        port = json.loads(line)["port"]
                        try:
                            with closing(
                                http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                            ) as c:
                                c.request("GET", "/health/live")
                                ready = c.getresponse().status == 200
                        except ConnectionRefusedError:
                            continue
                        if ready:
                            yield port
                            return
                time.sleep(0.05)
            raise TimeoutError("Local server did not become ready")
        finally:
            child.terminate()
            child.wait(timeout=10)


def verify(profile):
    subprocess.run([CLI, "init", "--data-dir", profile], check=True, timeout=15)
    settings = profile / "plugins.json"
    settings.write_bytes(Path(__file__).with_name("approval.json").read_bytes())
    if os.name != "nt":
        settings.chmod(0o600)
    headers = {
        "Authorization": "Bearer " + (profile / "local.token").read_text().strip(),
        "Content-Type": "application/json",
    }

    def request(path, data=None, **extra):
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as client:
            client.request(
                "POST" if data else "GET",
                "/api/v1/" + path,
                json.dumps(data) if data else None,
                headers | extra,
            )
            response = client.getresponse()
            if response.status >= 300:
                raise RuntimeError(f"Unexpected response {response.status}")
            return json.load(response)

    with serve(profile, "--enable-plugins") as port:
        tool = next(t for t in request("tools") if t["name"] == "plugin_notes")
        graph = {
            "schema_version": 1,
            "max_model_calls": 1,
            "max_tool_calls": 1,
            "output": "demo",
            "nodes": [
                {
                    "kind": "fixture_agent",
                    "id": "demo",
                    "tools": ["plugin_notes"],
                    "tool_revision": tool["digest"],
                    "required_terms": ["rollback"],
                }
            ],
        }
        revision = request("workflows/example/revisions", graph)["revision"]
        body = {"workflow_id": "example", "revision": revision}
        run_id = request("runs", body, **{"Idempotency-Key": "enabled"})["id"]
        wait_for_run(request, run_id, "succeeded")
        if not request(f"runs/{run_id}")["result"]["findings"][0]["present"]:
            raise RuntimeError("Missing plugin result")
    with serve(profile) as port:
        if any(t["name"] == "plugin_notes" for t in request("tools")):
            raise RuntimeError("Unexpected activation")
        run_id = request("runs", body, **{"Idempotency-Key": "disabled"})["id"]
        wait_for_run(request, run_id, "failed")
        if request(f"runs/{run_id}/tools")[0]["state"] != "rejected":
            raise RuntimeError("Unapproved dispatch")
    print("Installed plugin succeeded. Restart without activation denied the same revision.")


def wait_for_run(request, run_id, want):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if request(f"runs/{run_id}")["status"] == want:
            return
        time.sleep(0.05)
    raise TimeoutError("Unexpected run outcome")


if __name__ == "__main__":
    temp = TemporaryDirectory(prefix="agentos-plugin-")
    try:
        verify(Path(temp.name) / "profile")
    finally:
        # The Windows launcher can exit before the runtime releases its WAL handles.
        deadline = time.monotonic() + 5
        while True:
            try:
                temp.cleanup()
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
