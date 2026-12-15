(function () {
  "use strict";

  const state = {
    token: "",
    selectedRunId: null,
  };

  const DEFAULT_WORKFLOW = {
    schema_version: 1,
    max_model_calls: 3,
    max_tool_calls: 1,
    output: "review",
    nodes: [
      {
        kind: "fixture_agent",
        id: "operator-checklist",
        required_terms: ["migration", "rollback"],
      },
      {
        kind: "fixture_agent",
        id: "user-checklist",
        required_terms: ["compatibility", "known issues"],
      },
      {
        kind: "join",
        id: "review",
        depends_on: ["operator-checklist", "user-checklist"],
      },
    ],
  };

  function $(id) {
    return document.getElementById(id);
  }

  async function api(method, path, body, extraHeaders) {
    const headers = Object.assign({}, extraHeaders || {});
    if (state.token) {
      headers["Authorization"] = "Bearer " + state.token;
    }
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(path, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      credentials: "omit",
    });
    const text = await resp.text();
    const data = text ? JSON.parse(text) : null;
    if (!resp.ok) {
      const msg = data && data.title ? data.code + ": " + data.title : "HTTP " + resp.status;
      throw new Error(msg);
    }
    return data;
  }

  function randomKey() {
    return "ui-" + Math.random().toString(16).slice(2) + Date.now().toString(16);
  }

  function renderDag() {
    const svg = $("dag-canvas");
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    let spec;
    try {
      spec = JSON.parse($("wf-json").value);
    } catch (err) {
      $("wf-feedback").textContent = "JSON parse error: " + err.message;
      return;
    }
    const nodes = Array.isArray(spec.nodes) ? spec.nodes : [];
    const depth = {};
    nodes.forEach((n) => { depth[n.id] = 0; });
    for (let i = 0; i < nodes.length; i++) {
      nodes.forEach((n) => {
        (n.depends_on || []).forEach((p) => {
          if (depth[p] !== undefined) {
            depth[n.id] = Math.max(depth[n.id], depth[p] + 1);
          }
        });
      });
    }
    const columns = {};
    nodes.forEach((n) => {
      const col = depth[n.id] || 0;
      columns[col] = columns[col] || [];
      columns[col].push(n);
    });
    const pos = {};
    Object.keys(columns).forEach((c) => {
      const col = Number(c);
      columns[c].forEach((n, idx) => {
        pos[n.id] = { x: 40 + col * 210, y: 40 + idx * 96 };
      });
    });

    const ns = "http://www.w3.org/2000/svg";
    nodes.forEach((n) => {
      (n.depends_on || []).forEach((p) => {
        if (!pos[p] || !pos[n.id]) return;
        const line = document.createElementNS(ns, "line");
        line.setAttribute("x1", String(pos[p].x + 160));
        line.setAttribute("y1", String(pos[p].y + 28));
        line.setAttribute("x2", String(pos[n.id].x));
        line.setAttribute("y2", String(pos[n.id].y + 28));
        line.setAttribute("stroke", "#4f8cff");
        line.setAttribute("stroke-width", "2");
        svg.appendChild(line);
      });
    });

    nodes.forEach((n) => {
      const p = pos[n.id];
      const g = document.createElementNS(ns, "g");
      const rect = document.createElementNS(ns, "rect");
      rect.setAttribute("x", String(p.x));
      rect.setAttribute("y", String(p.y));
      rect.setAttribute("width", "160");
      rect.setAttribute("height", "56");
      rect.setAttribute("rx", "8");
      rect.setAttribute("fill", "#1b263b");
      rect.setAttribute("stroke", n.id === spec.output ? "#38c172" : "#2a3954");
      rect.setAttribute("stroke-width", "2");
      g.appendChild(rect);

      const t1 = document.createElementNS(ns, "text");
      t1.setAttribute("x", String(p.x + 10));
      t1.setAttribute("y", String(p.y + 23));
      t1.setAttribute("fill", "#e6edf7");
      t1.setAttribute("font-size", "12");
      t1.setAttribute("font-weight", "600");
      t1.textContent = n.id;
      g.appendChild(t1);

      const t2 = document.createElementNS(ns, "text");
      t2.setAttribute("x", String(p.x + 10));
      t2.setAttribute("y", String(p.y + 42));
      t2.setAttribute("fill", "#93a4bf");
      t2.setAttribute("font-size", "11");
      t2.textContent = n.kind + (n.mode ? " (" + n.mode + ")" : "");
      g.appendChild(t2);
      svg.appendChild(g);
    });
    $("wf-feedback").textContent = "Rendered " + nodes.length + " nodes.";
  }

  function appendNode(template) {
    try {
      const spec = JSON.parse($("wf-json").value);
      spec.nodes = spec.nodes || [];
      spec.nodes.push(template);
      spec.output = template.id;
      $("wf-json").value = JSON.stringify(spec, null, 2);
      renderDag();
    } catch (err) {
      $("wf-feedback").textContent = err.message;
    }
  }

  async function refreshOverview() {
    const [metrics, tools, sandbox] = await Promise.all([
      api("GET", "/api/v1/metrics"),
      api("GET", "/api/v1/tools"),
      api("GET", "/api/v1/sandbox/status"),
    ]);
    const grid = $("metrics-grid");
    grid.textContent = "";
    const cards = [
      ["Total Runs", metrics.runs_total],
      ["Step Attempts", metrics.step_attempts_total],
      ["Tool Operations", metrics.tool_operations_total],
      ["Artifacts / Evals", metrics.artifacts_total + " / " + metrics.eval_runs_total],
    ];
    cards.forEach(([label, val]) => {
      const div = document.createElement("div");
      div.className = "card";
      const l = document.createElement("div");
      l.className = "metric-label";
      l.textContent = label;
      const v = document.createElement("div");
      v.className = "metric-val";
      v.textContent = String(val);
      div.appendChild(l);
      div.appendChild(v);
      grid.appendChild(div);
    });

    const tList = $("tools-list");
    tList.textContent = "";
    tools.forEach((t) => {
      const row = document.createElement("div");
      row.className = "row-item";
      row.textContent = t.name + " [" + t.effect + "] — " + (t.enabled ? "enabled" : "disabled");
      tList.appendChild(row);
    });
    $("sandbox-box").textContent = JSON.stringify(sandbox, null, 2);
  }

  async function refreshRuns() {
    const runs = await api("GET", "/api/v1/runs");
    const list = $("runs-list");
    list.textContent = "";
    runs.forEach((r) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const left = document.createElement("span");
      left.textContent = r.workflow_id + " (" + r.id.slice(0, 8) + ") — " + r.status;
      const btn = document.createElement("button");
      btn.textContent = "Inspect";
      btn.addEventListener("click", async () => {
        state.selectedRunId = r.id;
        const [detail, steps, cps] = await Promise.all([
          api("GET", "/api/v1/runs/" + r.id),
          api("GET", "/api/v1/runs/" + r.id + "/steps"),
          api("GET", "/api/v1/runs/" + r.id + "/checkpoints"),
        ]);
        $("run-detail").textContent = JSON.stringify({ run: detail, steps, checkpoints: cps }, null, 2);
      });
      row.appendChild(left);
      row.appendChild(btn);
      list.appendChild(row);
    });
  }

  async function refreshApprovals() {
    const [apprs, arts] = await Promise.all([
      api("GET", "/api/v1/approvals"),
      api("GET", "/api/v1/artifacts"),
    ]);
    const aList = $("approvals-list");
    aList.textContent = "";
    apprs.forEach((a) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const label = document.createElement("span");
      label.textContent = a.action + " (" + a.status + ") — run " + a.run_id.slice(0, 8);
      row.appendChild(label);
      if (a.status === "pending") {
        const actions = document.createElement("div");
        const ok = document.createElement("button");
        ok.className = "primary";
        ok.textContent = "Approve";
        ok.addEventListener("click", async () => {
          await api("POST", "/api/v1/approvals/" + a.id + "/decision", { decision: "approve" });
          await refreshApprovals();
        });
        const no = document.createElement("button");
        no.className = "danger";
        no.textContent = "Deny";
        no.addEventListener("click", async () => {
          await api("POST", "/api/v1/approvals/" + a.id + "/decision", { decision: "deny" });
          await refreshApprovals();
        });
        actions.appendChild(ok);
        actions.appendChild(no);
        row.appendChild(actions);
      }
      aList.appendChild(row);
    });

    const artList = $("artifacts-list");
    artList.textContent = "";
    arts.forEach((art) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const label = document.createElement("span");
      label.textContent = art.name + " (" + art.size_bytes + " B)";
      const view = document.createElement("button");
      view.textContent = "View";
      view.addEventListener("click", async () => {
        const full = await api("GET", "/api/v1/artifacts/" + art.id);
        $("artifact-detail").textContent = JSON.stringify(full, null, 2);
      });
      row.appendChild(label);
      row.appendChild(view);
      artList.appendChild(row);
    });
  }

  async function refreshObservability() {
    const [evals, traces] = await Promise.all([
      api("GET", "/api/v1/evals/runs"),
      api("GET", "/api/v1/traces"),
    ]);
    const eList = $("evals-list");
    eList.textContent = "";
    evals.forEach((e) => {
      const row = document.createElement("div");
      row.className = "row-item";
      row.textContent = e.suite_name + " — score " + e.score + " (" + e.passed_cases + "/" + e.total_cases + ")";
      eList.appendChild(row);
    });
    const trList = $("traces-list");
    trList.textContent = "";
    traces.slice(0, 50).forEach((s) => {
      const row = document.createElement("div");
      row.className = "row-item";
      row.textContent = "[" + s.kind + "] " + s.name + " (" + s.status + ", " + s.duration_ms + "ms)";
      trList.appendChild(row);
    });
  }

  async function refreshSchedules() {
    const scheds = await api("GET", "/api/v1/schedules");
    const list = $("schedules-list");
    list.textContent = "";
    scheds.forEach((s) => {
      const row = document.createElement("div");
      row.className = "row-item";
      row.textContent = s.name + " (" + s.status + ", every " + s.interval_seconds + "s, runs=" + s.run_count + ")";
      list.appendChild(row);
    });
  }

  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $("tab-" + btn.dataset.tab).classList.add("active");
    });
  });

  $("connect-btn").addEventListener("click", async () => {
    state.token = $("token-input").value.trim();
    try {
      const ws = await api("GET", "/api/v1/workspaces/local");
      $("conn-status").textContent = "Connected (" + ws.id + ")";
      $("conn-status").classList.add("ok");
      await Promise.all([refreshOverview(), refreshRuns(), refreshApprovals(), refreshObservability(), refreshSchedules()]);
    } catch (err) {
      $("conn-status").textContent = err.message;
      $("conn-status").classList.remove("ok");
    }
  });

  $("wf-json").value = JSON.stringify(DEFAULT_WORKFLOW, null, 2);
  $("wf-json").addEventListener("input", renderDag);
  renderDag();

  $("add-agent-btn").addEventListener("click", () => {
    appendNode({ kind: "fixture_agent", id: "agent-" + Date.now().toString().slice(-4), required_terms: ["migration"] });
  });
  $("add-approval-btn").addEventListener("click", () => {
    const spec = JSON.parse($("wf-json").value);
    const parent = spec.output || (spec.nodes[0] && spec.nodes[0].id);
    appendNode({ kind: "approval", id: "gate-" + Date.now().toString().slice(-4), mode: "durable", depends_on: parent ? [parent] : [] });
  });
  $("add-join-btn").addEventListener("click", () => {
    const spec = JSON.parse($("wf-json").value);
    const ids = (spec.nodes || []).slice(-2).map((n) => n.id);
    appendNode({ kind: "join", id: "join-" + Date.now().toString().slice(-4), depends_on: ids });
  });

  $("validate-wf-btn").addEventListener("click", async () => {
    try {
      const wfId = $("wf-id").value.trim() || "draft";
      const spec = JSON.parse($("wf-json").value);
      const res = await api("POST", "/api/v1/workflows/" + wfId + "/validate", spec);
      $("wf-feedback").textContent = "Valid revision: " + res.revision;
    } catch (err) {
      $("wf-feedback").textContent = "Invalid: " + err.message;
    }
  });

  $("publish-wf-btn").addEventListener("click", async () => {
    try {
      const wfId = $("wf-id").value.trim() || "draft";
      const spec = JSON.parse($("wf-json").value);
      const rev = await api("POST", "/api/v1/workflows/" + wfId + "/revisions", spec);
      const run = await api("POST", "/api/v1/runs", { workflow_id: wfId, revision: rev.revision }, { "Idempotency-Key": randomKey() });
      $("wf-feedback").textContent = "Submitted run " + run.id + " (" + run.status + ")";
      await refreshRuns();
    } catch (err) {
      $("wf-feedback").textContent = "Error: " + err.message;
    }
  });

  $("replay-run-btn").addEventListener("click", async () => {
    if (!state.selectedRunId) return;
    const res = await api("POST", "/api/v1/runs/" + state.selectedRunId + "/replay");
    $("run-detail").textContent = JSON.stringify(res, null, 2);
  });

  $("cancel-run-btn").addEventListener("click", async () => {
    if (!state.selectedRunId) return;
    const res = await api("POST", "/api/v1/runs/" + state.selectedRunId + "/cancel");
    $("run-detail").textContent = JSON.stringify(res, null, 2);
    await refreshRuns();
  });

  $("mem-search-btn").addEventListener("click", async () => {
    const q = $("mem-query").value.trim();
    if (!q) return;
    const res = await api("POST", "/api/v1/memory/search", { query: q, limit: 5 });
    $("mem-results").textContent = JSON.stringify(res, null, 2);
  });

  $("refresh-overview").addEventListener("click", refreshOverview);
  $("refresh-runs").addEventListener("click", refreshRuns);
  $("refresh-approvals").addEventListener("click", refreshApprovals);
  $("refresh-obs").addEventListener("click", refreshObservability);
  $("refresh-schedules").addEventListener("click", refreshSchedules);
})();
