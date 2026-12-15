"""Phase 10 local web dashboard and visual DAG editor tests."""

from __future__ import annotations

import http.client
from contextlib import closing
from pathlib import Path

import pytest
from agentos import AgentOSClient
from test_local_foundation import cli, get, server
from test_workflow_http import EXAMPLE

pytestmark = pytest.mark.foundation


def _raw_get(port: int, path: str) -> tuple[int, dict[str, str], str]:
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
        conn.request("GET", path)
        resp = conn.getresponse()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers, resp.read().decode("utf-8")


def test_ui_disabled_by_default_and_hardened_when_enabled(tmp_path: Path) -> None:
    profile = tmp_path / "ui_profile"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    token = (profile / "local.token").read_text(encoding="ascii").strip()

    # Disabled by default -> 404.
    with server(profile, tmp_path / "off.log") as port:
        status, _, _ = _raw_get(port, "/ui")
        assert status == 404

    # Enabled with --enable-ui -> strict CSP, zero external CDNs, no token leakage.
    with server(profile, tmp_path / "on.log", "--enable-ui") as port:
        status, headers, html = _raw_get(port, "/ui")
        assert status == 200
        assert "script-src 'self'" in headers["content-security-policy"]
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert headers["x-frame-options"] == "DENY"
        assert headers["referrer-policy"] == "no-referrer"
        assert headers["cache-control"] == "no-store"
        assert "AgentOS Control Plane" in html
        assert "dag-canvas" in html
        assert "node-inspector" in html
        assert "run-dag-canvas" in html
        assert "sb-check-btn" in html
        assert token not in html
        assert "https://" not in html
        assert "style=" not in html

        js_status, js_headers, js = _raw_get(port, "/ui/app.js")
        assert js_status == 200
        assert "renderDag" in js
        assert "renderNodeInspector" in js
        assert "renderRunMiniDag" in js
        assert token not in js
        assert "https://" not in js
        assert "script-src 'self'" in js_headers["content-security-policy"]

        css_status, _, css = _raw_get(port, "/ui/styles.css")
        assert css_status == 200 and ".dag-svg" in css

        assert _raw_get(port, "/ui/unknown.js")[0] == 404
        assert get(port, "/api/v1/runs")[0] == 401

        client = AgentOSClient.from_local_profile(profile, port=port)
        rev = client.publish_workflow("ui-wf", EXAMPLE.read_text(encoding="utf-8"))
        run = client.submit_run("ui-wf", rev.revision)
        client.wait_for_run(run.id)
        listed = client.list_runs()
        assert any(item.id == run.id for item in listed)
