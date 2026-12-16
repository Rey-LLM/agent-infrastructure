(function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  const TEMPLATES = {
    release_review: {
      schema_version: 1,
      max_model_calls: 3,
      max_tool_calls: 1,
      output: "review",
      nodes: [
        { kind: "fixture_agent", id: "operator-checklist", required_terms: ["migration", "rollback"] },
        { kind: "fixture_agent", id: "user-checklist", required_terms: ["compatibility", "known issues"] },
        { kind: "join", id: "review", depends_on: ["operator-checklist", "user-checklist"], policy: "fail_fast" },
      ],
    },
    approval_publish: {
      schema_version: 1,
      max_model_calls: 3,
      max_tool_calls: 1,
      output: "publisher",
      nodes: [
        { kind: "fixture_agent", id: "operator-checklist", required_terms: ["migration", "rollback"] },
        { kind: "fixture_agent", id: "user-checklist", required_terms: ["compatibility", "known issues"] },
        { kind: "join", id: "review", depends_on: ["operator-checklist", "user-checklist"] },
        { kind: "approval", id: "publish-gate", depends_on: ["review"], mode: "durable", action: "publish_report", ttl_seconds: 3600 },
        { kind: "fixture_agent", id: "publisher", depends_on: ["publish-gate"], tools: ["publish_report"], required_terms: ["migration"] },
      ],
    },
    memory_review: {
      schema_version: 1,
      max_model_calls: 2,
      max_tool_calls: 0,
      output: "memory-check",
      nodes: [
        { kind: "fixture_agent", id: "memory-check", memory_query: "rollback", required_terms: ["migration", "rollback"] },
      ],
    },
    conditional_branch: {
      schema_version: 1,
      max_model_calls: 2,
      max_tool_calls: 1,
      output: "final-join",
      nodes: [
        { kind: "fixture_agent", id: "audit", tools: ["read_notes"], required_terms: ["migration", "rollback"] },
        { kind: "transform", id: "missing-only", depends_on: ["audit"], when: "any_missing", select: "missing" },
        { kind: "transform", id: "present-only", depends_on: ["audit"], when: "all_present", select: "present" },
        { kind: "join", id: "final-join", depends_on: ["missing-only", "present-only"], policy: "collect" },
      ],
    },
    multi_agent_triage: {
      schema_version: 1,
      max_model_calls: 4,
      max_tool_calls: 2,
      output: "triage-brief",
      nodes: [
        { kind: "fixture_agent", id: "security-reviewer", tools: ["read_notes"], required_terms: ["migration", "rollback"] },
        { kind: "fixture_agent", id: "ops-reviewer", required_terms: ["migration", "recovery"] },
        { kind: "fixture_agent", id: "compat-reviewer", required_terms: ["compatibility", "known issues"] },
        { kind: "join", id: "triage-join", depends_on: ["security-reviewer", "ops-reviewer", "compat-reviewer"], policy: "collect" },
        { kind: "transform", id: "missing-gaps", depends_on: ["triage-join"], when: "any_missing", select: "missing" },
        { kind: "fan_out", id: "bounded-actions", depends_on: ["missing-gaps"], max_items: 8 },
        { kind: "approval", id: "triage-signoff", depends_on: ["bounded-actions"], mode: "durable", action: "publish_report", ttl_seconds: 3600 },
        { kind: "fixture_agent", id: "triage-brief", depends_on: ["triage-signoff"], tools: ["publish_report"], required_terms: ["migration"] },
      ],
    },
    free_gateway_review: {
      schema_version: 1,
      max_model_calls: 2,
      max_tool_calls: 0,
      output: "gateway-agent",
      nodes: [
        { kind: "fixture_agent", id: "gateway-agent", required_terms: ["migration", "compatibility"], model_route: "free-review", routing_mode: "free_only" },
      ],
    },
  };

  const DEFAULT_EVAL_CASES = [
    {
      id: "full-coverage",
      notes: "This migration includes rollback steps, compatibility guarantees, and known issues.",
      expected_terms: { migration: true, rollback: true, compatibility: true, "known issues": true },
    },
    {
      id: "missing-rollback",
      notes: "This migration maintains compatibility.",
      expected_terms: { migration: true, rollback: false, compatibility: true, "known issues": false },
    },
  ];

  const state = {
    token: "",
    connected: false,
    autoTimer: null,
    selectedNodeId: null,
    positions: {},
    zoom: 1,
    dragging: null,
    workflows: [],
    runs: [],
    selectedRunId: null,
    selectedRunData: null,
    selectedSubtab: "steps",
    lastReplay: null,
    lastDiagnosis: null,
    gatewayRoutes: [],
    selectedArtifact: null,
    lastSessionRev: 0,
  };

  function $(id) { return document.getElementById(id); }

  function toast(message, kind) {
    const el = document.createElement("div");
    el.className = "toast" + (kind ? " " + kind : "");
    el.textContent = message;
    $("toast-stack").appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  function statusPill(status) {
    const span = document.createElement("span");
    let cls = "pill-muted";
    if (["succeeded", "approved", "active", "ok", "ready", "completed", "match", "healthy", "selected"].includes(status)) cls = "pill-ok";
    else if (["waiting_approval", "pending", "paused", "queued", "incomplete", "degraded", "fallback_eligible", "skipped_remote"].includes(status)) cls = "pill-warn";
    else if (["failed", "denied", "expired", "cancelled", "rejected", "error", "different", "rate_limited", "circuit_open", "attempted_failed", "unreachable", "http_error"].includes(status)) cls = "pill-err";
    else if (["running", "claimed"].includes(status)) cls = "pill-info";
    span.className = "pill " + cls;
    span.textContent = status;
    return span;
  }

  async function api(method, path, body, extraHeaders) {
    if (!state.token) throw new Error("Connect with your local token first.");
    const headers = Object.assign({}, extraHeaders || {});
    if (state.token) headers["Authorization"] = "Bearer " + state.token;
    if (body !== undefined) headers["Content-Type"] = "application/json";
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

  function randomKey(prefix) {
    return (prefix || "ui") + "-" + Math.random().toString(16).slice(2) + Date.now().toString(16);
  }

  async function checkHealth() {
    try {
      const resp = await fetch("/health/ready", { credentials: "omit" });
      const pill = $("health-pill");
      if (resp.ok) {
        pill.textContent = "API Ready";
        pill.className = "pill pill-ok";
      } else {
        pill.textContent = "Unready";
        pill.className = "pill pill-err";
      }
    } catch (_) {
      $("health-pill").textContent = "Offline";
      $("health-pill").className = "pill pill-err";
    }
  }

  function workflowId() {
    const id = $("wf-id").value.trim();
    if (!/^[a-z0-9_-]{1,64}$/.test(id)) {
      throw new Error("Use 1–64 lowercase letters, digits, underscores or hyphens for the workflow ID.");
    }
    return id;
  }

  function parseEditorSpec() {
    const spec = JSON.parse($("wf-json").value);
    if (!Array.isArray(spec?.nodes) || spec.nodes.length > 16 ||
        spec.nodes.some(n => typeof n?.id !== "string" || typeof n.kind !== "string" ||
          ["tools", "depends_on", "required_terms"].some(key => n[key] !== undefined &&
            (!Array.isArray(n[key]) || n[key].some(v => typeof v !== "string"))))) {
      throw new Error("Use up to 16 nodes with an ID, kind and valid lists.");
    }
    return spec;
  }

  function writeEditorSpec(spec) {
    $("wf-json").value = JSON.stringify(spec, null, 2);
    renderDag();
    renderNodeInspector();
  }

  function computeAutoLayout(spec) {
    const nodes = Array.isArray(spec.nodes) ? spec.nodes : [];
    const depth = Object.create(null);
    nodes.forEach((n) => { depth[n.id] = 0; });
    for (let i = 0; i < nodes.length; i++) {
      nodes.forEach((n) => {
        (n.depends_on || []).forEach((p) => {
          if (depth[p] !== undefined) depth[n.id] = Math.max(depth[n.id], depth[p] + 1);
        });
      });
    }
    const cols = {};
    nodes.forEach((n) => {
      const c = depth[n.id] || 0;
      cols[c] = cols[c] || [];
      cols[c].push(n);
    });
    const nextPos = Object.create(null);
    const rows = Math.max(1, ...Object.values(cols).map((col) => col.length));
    Object.keys(cols).forEach((c) => {
      cols[c].forEach((n, idx) => {
        nextPos[n.id] = { x: 40 + Number(c) * 210, y: 42 + (idx + (rows - cols[c].length) / 2) * 106 };
      });
    });
    return nextPos;
  }

  function addArrowMarker(svg, id, color) {
    const defs = document.createElementNS(SVG_NS, "defs");
    const marker = document.createElementNS(SVG_NS, "marker");
    marker.setAttribute("id", id);
    marker.setAttribute("viewBox", "0 0 10 10");
    marker.setAttribute("refX", "9");
    marker.setAttribute("refY", "5");
    marker.setAttribute("markerWidth", "6");
    marker.setAttribute("markerHeight", "6");
    marker.setAttribute("orient", "auto-start-reverse");
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", "M 0 1 L 10 5 L 0 9 z");
    path.setAttribute("fill", color);
    marker.appendChild(path);
    defs.appendChild(marker);
    svg.appendChild(defs);
  }

  function renderDag() {
    const svg = $("dag-canvas");
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    let spec;
    try {
      spec = parseEditorSpec();
    } catch (err) {
      $("wf-feedback").textContent = err instanceof SyntaxError ? "JSON Error" : err.message;
      document.querySelectorAll(".editor-toolbar [id^=add-], #auto-layout-btn").forEach(b => { b.disabled = true; });
      $("delete-node-btn").classList.add("hidden");
      $("wf-feedback").className = "pill pill-err";
      return;
    }

    document.querySelectorAll(".editor-toolbar [id^=add-], #auto-layout-btn").forEach(b => { b.disabled = false; });
    const nodes = spec.nodes;
    const autoPos = computeAutoLayout(spec);
    nodes.forEach((n) => {
      if (!state.positions[n.id]) state.positions[n.id] = autoPos[n.id];
    });

    const vbW = Math.round(Math.max(490, ...nodes.map(n => state.positions[n.id].x + 208)) / state.zoom);
    const vbH = Math.round(Math.max(238, ...nodes.map(n => state.positions[n.id].y + 106)) / state.zoom);
    svg.setAttribute("viewBox", "0 0 " + vbW + " " + vbH);
    addArrowMarker(svg, "dag-arrow", "#3b82f6");

    // Draw curved edges
    nodes.forEach((n) => {
      (n.depends_on || []).forEach((p) => {
        const a = state.positions[p];
        const b = state.positions[n.id];
        if (!a || !b) return;
        const x1 = a.x + 168;
        const y1 = a.y + 32;
        const x2 = b.x;
        const y2 = b.y + 32;
        const cx = (x1 + x2) / 2;
        const path = document.createElementNS(SVG_NS, "path");
        path.setAttribute("d", "M " + x1 + " " + y1 + " C " + cx + " " + y1 + ", " + cx + " " + y2 + ", " + x2 + " " + y2);
        path.setAttribute("fill", "none");
        path.setAttribute("stroke", "#3b82f6");
        path.setAttribute("stroke-width", "2");
        path.setAttribute("marker-end", "url(#dag-arrow)");
        svg.appendChild(path);
        if (n.when && n.when !== "always") {
          const lbl = document.createElementNS(SVG_NS, "text");
          lbl.setAttribute("x", String(cx));
          lbl.setAttribute("y", String((y1 + y2) / 2 - 6));
          lbl.setAttribute("text-anchor", "middle");
          lbl.setAttribute("fill", "#f59e0b");
          lbl.setAttribute("font-size", "10");
          lbl.textContent = n.when;
          svg.appendChild(lbl);
        }
      });
    });

    // Draw nodes
    nodes.forEach((n) => {
      const pos = state.positions[n.id];
      const g = document.createElementNS(SVG_NS, "g");
      g.setAttribute("data-node-id", n.id);
      g.setAttribute("cursor", "grab");

      const isSelected = state.selectedNodeId === n.id;
      const isOutput = spec.output === n.id;
      let stroke = "#2a3b58";
      if (isSelected) stroke = "#60a5fa";
      else if (isOutput) stroke = "#10b981";
      else if (n.kind === "approval") stroke = "#f59e0b";

      const rect = document.createElementNS(SVG_NS, "rect");
      rect.setAttribute("x", String(pos.x));
      rect.setAttribute("y", String(pos.y));
      rect.setAttribute("width", "168");
      rect.setAttribute("height", "64");
      rect.setAttribute("rx", "9");
      rect.setAttribute("fill", isSelected ? "#1e2e4a" : "#151f33");
      rect.setAttribute("stroke", stroke);
      rect.setAttribute("stroke-width", isSelected ? "2.5" : "1.8");
      g.appendChild(rect);

      const title = document.createElementNS(SVG_NS, "text");
      title.setAttribute("x", String(pos.x + 11));
      title.setAttribute("y", String(pos.y + 24));
      title.setAttribute("fill", "#edf2f9");
      title.setAttribute("font-size", "12");
      title.setAttribute("font-weight", "600");
      title.textContent = n.id.length > 20 ? n.id.slice(0, 19) + "…" : n.id;
      g.appendChild(title);

      const sub = document.createElementNS(SVG_NS, "text");
      sub.setAttribute("x", String(pos.x + 11));
      sub.setAttribute("y", String(pos.y + 42));
      sub.setAttribute("fill", "#8fa3bf");
      sub.setAttribute("font-size", "11");
      const meta = n.kind === "approval" ? "approval (" + (n.mode || "closed") + ")" : n.kind;
      sub.textContent = meta;
      g.appendChild(sub);

      if (isOutput || (n.tools && n.tools.length)) {
        const tag = document.createElementNS(SVG_NS, "text");
        tag.setAttribute("x", String(pos.x + 11));
        tag.setAttribute("y", String(pos.y + 56));
        tag.setAttribute("fill", isOutput ? "#10b981" : "#60a5fa");
        tag.setAttribute("font-size", "10");
        tag.textContent = [n.tools && n.tools.length ? "tool:" + n.tools[0] : "", isOutput ? "OUTPUT" : ""].filter(Boolean).join(" • ");
        g.appendChild(tag);
      }

      g.setAttribute("tabindex", "0");
      g.setAttribute("role", "button");
      g.setAttribute("aria-label", "Edit " + n.id);
      g.setAttribute("aria-pressed", String(isSelected));
      g.addEventListener("keydown", (ev) => {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        ev.preventDefault();
        state.selectedNodeId = n.id;
        renderDag();
        renderNodeInspector();
        svg.querySelector('[aria-pressed="true"]').focus();
      });
      g.addEventListener("pointerdown", (ev) => {
        ev.preventDefault();
        state.selectedNodeId = n.id;
        const scaleX = 1 / svg.getScreenCTM().a;
        const scaleY = 1 / svg.getScreenCTM().d;
        state.dragging = {
          id: n.id,
          startX: ev.clientX,
          startY: ev.clientY,
          origX: pos.x,
          origY: pos.y,
          scaleX,
          scaleY,
        };
        renderDag();
        renderNodeInspector();
      });

      svg.appendChild(g);
    });

    $("wf-feedback").textContent = nodes.length + " nodes";
    $("wf-feedback").className = "pill pill-muted";
  }

  window.addEventListener("pointermove", (ev) => {
    if (!state.dragging) return;
    const d = state.dragging;
    const nx = Math.max(10, Math.round(d.origX + (ev.clientX - d.startX) * d.scaleX));
    const ny = Math.max(10, Math.round(d.origY + (ev.clientY - d.startY) * d.scaleY));
    state.positions[d.id] = { x: nx, y: ny };
    renderDag();
  });

  for (const event of ["pointerup", "pointercancel", "blur"]) {
    window.addEventListener(event, () => { state.dragging = null; });
  }

  function renderNodeInspector() {
    const container = $("node-inspector");
    const delBtn = $("delete-node-btn");
    container.textContent = "";
    let spec;
    try { spec = parseEditorSpec(); } catch (_) { return; }
    const nodes = Array.isArray(spec.nodes) ? spec.nodes : [];
    const node = nodes.find((n) => n.id === state.selectedNodeId);
    if (!node) {
      delBtn.classList.add("hidden");
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "Click a node on the canvas to inspect and edit its fields.";
      container.appendChild(p);
      return;
    }
    delBtn.classList.remove("hidden");

    function addField(labelText, inputEl) {
      const grp = document.createElement("div");
      grp.className = "field-group";
      const lbl = document.createElement("label");
      lbl.className = "field-label";
      lbl.textContent = labelText;
      if (inputEl.matches("input,select,textarea")) {
        inputEl.id = "node-field-" + container.children.length;
        lbl.htmlFor = inputEl.id;
      }
      grp.appendChild(lbl);
      grp.appendChild(inputEl);
      container.appendChild(grp);
    }

    const idIn = document.createElement("input");
    idIn.type = "text";
    idIn.value = node.id;
    idIn.addEventListener("change", () => {
      const nextId = idIn.value.trim();
      if (nextId === node.id) return;
      if (!nextId || nodes.some(n => n.id === nextId)) {
        idIn.value = node.id;
        toast("Choose a unique, nonempty node ID.", "err");
        return;
      }
      const oldId = node.id;
      node.id = nextId;
      nodes.forEach((other) => {
        if (other.depends_on) {
          other.depends_on = other.depends_on.map((dep) => (dep === oldId ? nextId : dep));
        }
      });
      if (spec.output === oldId) spec.output = nextId;
      state.positions[nextId] = state.positions[oldId];
      delete state.positions[oldId];
      state.selectedNodeId = nextId;
      writeEditorSpec(spec);
    });
    addField("Node ID", idIn);

    const outWrap = document.createElement("label");
    outWrap.className = "toggle-wrap";
    const outCheck = document.createElement("input");
    outCheck.type = "checkbox";
    outCheck.checked = spec.output === node.id;
    outCheck.addEventListener("change", () => {
      spec.output = node.id;
      writeEditorSpec(spec);
    });
    outWrap.appendChild(outCheck);
    outWrap.appendChild(document.createTextNode("Set as workflow output node"));
    container.appendChild(outWrap);

    const whenSel = document.createElement("select");
    ["always", "all_present", "any_missing"].forEach((opt) => {
      const o = document.createElement("option");
      o.value = opt;
      o.textContent = opt;
      if ((node.when || "always") === opt) o.selected = true;
      whenSel.appendChild(o);
    });
    whenSel.addEventListener("change", () => {
      if (whenSel.value === "always") delete node.when;
      else node.when = whenSel.value;
      writeEditorSpec(spec);
    });
    addField("Condition (when)", whenSel);

    // Dependencies checkboxes
    const depBox = document.createElement("div");
    depBox.className = "dep-list";
    nodes.filter((o) => o.id !== node.id).forEach((other) => {
      const lbl = document.createElement("label");
      lbl.className = "toggle-wrap";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = (node.depends_on || []).includes(other.id);
      cb.addEventListener("change", () => {
        const cur = new Set(node.depends_on || []);
        if (cb.checked) cur.add(other.id);
        else cur.delete(other.id);
        node.depends_on = Array.from(cur);
        if (!node.depends_on.length) delete node.depends_on;
        writeEditorSpec(spec);
      });
      lbl.appendChild(cb);
      lbl.appendChild(document.createTextNode(other.id));
      depBox.appendChild(lbl);
    });
    addField("Depends On", depBox);

    if (node.kind === "fixture_agent") {
      const termsIn = document.createElement("input");
      termsIn.type = "text";
      termsIn.value = (node.required_terms || []).join(", ");
      termsIn.addEventListener("change", () => {
        node.required_terms = termsIn.value.split(",").map((s) => s.trim()).filter(Boolean);
        writeEditorSpec(spec);
      });
      addField("Required Terms (comma-separated)", termsIn);

      const toolIn = document.createElement("input");
      toolIn.type = "text";
      toolIn.placeholder = "read_notes, mark_review, publish_report, mcp_*";
      toolIn.value = (node.tools && node.tools[0]) || "";
      toolIn.addEventListener("change", () => {
        const val = toolIn.value.trim();
        if (val) {
          node.tools = [val];
          spec.max_tool_calls = Math.max(spec.max_tool_calls || 0, 1);
        } else {
          delete node.tools;
        }
        writeEditorSpec(spec);
      });
      addField("Tool (optional)", toolIn);

      const memIn = document.createElement("input");
      memIn.type = "text";
      memIn.placeholder = "Optional lexical memory query";
      memIn.value = node.memory_query || "";
      memIn.addEventListener("change", () => {
        const val = memIn.value.trim();
        if (val) node.memory_query = val;
        else delete node.memory_query;
        writeEditorSpec(spec);
      });
      addField("Memory Query", memIn);

      const routeIn = document.createElement("input");
      routeIn.type = "text";
      routeIn.placeholder = "Optional gateway route (e.g. free-review)";
      routeIn.value = node.model_route || "";
      routeIn.addEventListener("change", () => {
        const val = routeIn.value.trim();
        if (val) node.model_route = val;
        else {
          delete node.model_route;
          delete node.routing_mode;
        }
        writeEditorSpec(spec);
      });
      addField("Model Route (Gateway)", routeIn);

      const modeSel = document.createElement("select");
      ["", "free_only", "local_only", "budget_controlled", "quality_first", "configured"].forEach((m) => {
        const o = document.createElement("option");
        o.value = m;
        o.textContent = m || "(route default)";
        if ((node.routing_mode || "") === m) o.selected = true;
        modeSel.appendChild(o);
      });
      modeSel.disabled = !node.model_route;
      modeSel.addEventListener("change", () => {
        if (modeSel.value && node.model_route) node.routing_mode = modeSel.value;
        else delete node.routing_mode;
        writeEditorSpec(spec);
      });
      addField("Routing Mode", modeSel);
    } else if (node.kind === "approval") {
      const modeSel = document.createElement("select");
      ["durable", "closed"].forEach((m) => {
        const o = document.createElement("option");
        o.value = m;
        o.textContent = m;
        if ((node.mode || "closed") === m) o.selected = true;
        modeSel.appendChild(o);
      });
      modeSel.addEventListener("change", () => { node.mode = modeSel.value; writeEditorSpec(spec); });
      addField("Approval Mode", modeSel);

      const actIn = document.createElement("input");
      actIn.type = "text";
      actIn.value = node.action || "";
      actIn.placeholder = "publish_report";
      actIn.addEventListener("change", () => {
        const v = actIn.value.trim();
        if (v) node.action = v; else delete node.action;
        writeEditorSpec(spec);
      });
      addField("Action Scope", actIn);
    } else if (node.kind === "join") {
      const polSel = document.createElement("select");
      ["fail_fast", "collect"].forEach((p) => {
        const o = document.createElement("option");
        o.value = p;
        o.textContent = p;
        if ((node.policy || "fail_fast") === p) o.selected = true;
        polSel.appendChild(o);
      });
      polSel.addEventListener("change", () => { node.policy = polSel.value; writeEditorSpec(spec); });
      addField("Join Policy", polSel);
    } else if (node.kind === "transform") {
      const sel = document.createElement("select");
      ["missing", "present"].forEach((p) => {
        const o = document.createElement("option");
        o.value = p;
        o.textContent = p;
        if ((node.select || "missing") === p) o.selected = true;
        sel.appendChild(o);
      });
      sel.addEventListener("change", () => { node.select = sel.value; writeEditorSpec(spec); });
      addField("Select Findings", sel);
    } else if (node.kind === "fan_out") {
      const maxIn = document.createElement("input");
      maxIn.type = "number";
      maxIn.min = "1";
      maxIn.max = "64";
      maxIn.value = String(node.max_items || 16);
      maxIn.addEventListener("change", () => { node.max_items = Number(maxIn.value) || 16; writeEditorSpec(spec); });
      addField("Max Items", maxIn);
    }
  }

  function renderRunMiniDag(spec, steps) {
    const svg = $("run-dag-canvas");
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    if (!spec || !Array.isArray(spec.nodes)) return;
    const statusById = Object.create(null);
    (steps || []).forEach((s) => { statusById[s.node_id] = s.status; });
    const pos = computeAutoLayout(spec);
    const width = Math.max(390, ...Object.values(pos).map(p => p.x * 0.72 + 150));
    const height = Math.max(150, ...Object.values(pos).map(p => p.y * 0.55 + 68));
    svg.setAttribute("viewBox", [0, 0, width, height].join(" "));
    addArrowMarker(svg, "mini-arrow", "#64748b");
    spec.nodes.forEach((n) => {
      (n.depends_on || []).forEach((p) => {
        if (!pos[p] || !pos[n.id]) return;
        const line = document.createElementNS(SVG_NS, "line");
        line.setAttribute("x1", String(pos[p].x * 0.72 + 108));
        line.setAttribute("y1", String(pos[p].y * 0.55 + 22));
        line.setAttribute("x2", String(pos[n.id].x * 0.72));
        line.setAttribute("y2", String(pos[n.id].y * 0.55 + 22));
        line.setAttribute("stroke", "#475569");
        line.setAttribute("stroke-width", "1.5");
        line.setAttribute("marker-end", "url(#mini-arrow)");
        svg.appendChild(line);
      });
    });
    spec.nodes.forEach((n) => {
      const st = statusById[n.id] || "pending";
      const colors = { succeeded: "#10b981", failed: "#ef4444", waiting_approval: "#f59e0b", claimed: "#3b82f6", skipped: "#64748b" };
      const stroke = colors[st] || "#334155";
      const x = Math.round(pos[n.id].x * 0.72);
      const y = Math.round(pos[n.id].y * 0.55);
      const rect = document.createElementNS(SVG_NS, "rect");
      rect.setAttribute("x", String(x));
      rect.setAttribute("y", String(y));
      rect.setAttribute("width", "108");
      rect.setAttribute("height", "44");
      rect.setAttribute("rx", "7");
      rect.setAttribute("fill", "#141d2e");
      rect.setAttribute("stroke", stroke);
      rect.setAttribute("stroke-width", "2");
      svg.appendChild(rect);
      const t1 = document.createElementNS(SVG_NS, "text");
      t1.setAttribute("x", String(x + 7));
      t1.setAttribute("y", String(y + 18));
      t1.setAttribute("fill", "#edf2f9");
      t1.setAttribute("font-size", "10");
      t1.setAttribute("font-weight", "600");
      t1.textContent = n.id.length > 17 ? n.id.slice(0, 16) + "…" : n.id;
      svg.appendChild(t1);
      const t2 = document.createElementNS(SVG_NS, "text");
      t2.setAttribute("x", String(x + 7));
      t2.setAttribute("y", String(y + 34));
      t2.setAttribute("fill", stroke);
      t2.setAttribute("font-size", "9");
      t2.textContent = st;
      svg.appendChild(t2);
    });
  }

  function renderRunSubpanel() {
    const box = $("run-subpanel");
    box.textContent = "";
    const d = state.selectedRunData;
    if (!d) {
      box.textContent = "Select a run to inspect steps, events, tools, checkpoints, replay diffs, and traces.";
      return;
    }
    const tab = state.selectedSubtab;
    if (tab === "steps") {
      const attempts = d.steps.flatMap((step) => step.attempts.length
        ? step.attempts.map((attempt, index) => ({ step, attempt, index }))
        : [{ step }]);
      attempts.sort((a, b) => (a.attempt?.started_at ?? Infinity) - (b.attempt?.started_at ?? Infinity));
      attempts.forEach(({ step, attempt, index }) => {
        const row = document.createElement("div");
        row.className = "row-item attempt";
        const meta = document.createElement("div");
        meta.className = "row-meta";
        const title = document.createElement("span");
        title.className = "row-title";
        title.textContent = step.node_id + (index ? " · attempt " + (index + 1) : "");
        const sub = document.createElement("span");
        sub.className = "row-sub";
        if (attempt) {
          const duration = attempt.finished_at == null ? "in progress" : (attempt.finished_at - attempt.started_at) + " ms";
          const time = new Date(attempt.started_at).toISOString().slice(11, 23);
          sub.textContent = [time + " UTC", duration, "fence " + attempt.fence,
            "model calls " + attempt.model_calls, "tools " + attempt.tool_calls, attempt.error_code].filter(Boolean).join("  ·  ");
        } else {
          sub.textContent = step.error_code || "No local attempt recorded";
        }
        meta.append(title, sub);
        row.append(meta, statusPill(attempt?.status ?? step.status));
        box.append(row);
      });
    } else if (tab === "diagnosis") {
      const diag = state.lastDiagnosis && state.lastDiagnosis.run_id === state.selectedRunId ? state.lastDiagnosis : null;
      if (!diag) {
        box.textContent = "Loading run diagnosis…";
        api("GET", "/api/v1/runs/" + state.selectedRunId + "/diagnosis").then((res) => {
          state.lastDiagnosis = res;
          if (state.selectedSubtab === "diagnosis" && state.selectedRunId === res.run_id) renderRunSubpanel();
        }).catch((err) => {
          box.textContent = "Diagnosis unavailable: " + err.message;
        });
        return;
      }
      const card = document.createElement("div");
      card.className = "diag-card";
      const head = document.createElement("div");
      head.className = "toolbar";
      head.appendChild(statusPill(diag.outcome));
      const cat = document.createElement("span");
      cat.className = "pill pill-muted";
      cat.textContent = diag.root_cause_category;
      head.appendChild(cat);
      if (diag.recommended_fork_checkpoint_id) {
        const forkBtn = document.createElement("button");
        forkBtn.className = "btn btn-primary btn-sm";
        forkBtn.textContent = "Fork Safe Checkpoint";
        forkBtn.addEventListener("click", async () => {
          try {
            if (!window.confirm("Start a live run from recommended checkpoint " + diag.recommended_fork_checkpoint_id.slice(0, 10) + "?")) return;
            const forked = await api("POST", "/api/v1/checkpoints/" + diag.recommended_fork_checkpoint_id + "/fork", undefined, { "Idempotency-Key": randomKey("fork") });
            toast("Forked run " + forked.id.slice(0, 8), "ok");
            await showRun(forked.id);
          } catch (err) { toast(err.message, "err"); }
        });
        head.appendChild(forkBtn);
      }
      const sum = document.createElement("p");
      sum.textContent = diag.summary;
      const stats = document.createElement("div");
      stats.className = "stat-strip";
      [
        "Duration: " + diag.total_duration_ms + "ms",
        "Attempts: " + diag.total_attempts,
        "Retries: " + diag.retried_steps,
        "Model calls: " + diag.total_model_calls,
        "Tool calls: " + diag.total_tool_calls,
      ].forEach((txt) => {
        const chip = document.createElement("span");
        chip.className = "stat-chip";
        chip.textContent = txt;
        stats.appendChild(chip);
      });
      const ul = document.createElement("ul");
      ul.className = "diag-list";
      diag.remediations.forEach((stepTxt) => {
        const li = document.createElement("li");
        li.textContent = stepTxt;
        ul.appendChild(li);
      });
      card.append(head, sum, stats, ul);
      box.appendChild(card);

      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      const tbl = document.createElement("table");
      tbl.className = "diff-table";
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      ["Node", "Kind", "Status", "Attempts", "Time", "Error"].forEach((h) => {
        const th = document.createElement("th");
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      diag.node_timeline.forEach((nd) => {
        const tr = document.createElement("tr");
        [nd.node_id, nd.kind, nd.status, String(nd.attempts), nd.duration_ms + "ms", nd.error_code || "-"].forEach((val) => {
          const td = document.createElement("td");
          td.textContent = val;
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      wrap.appendChild(tbl);
      box.appendChild(wrap);
    } else if (tab === "events") {
      d.events.forEach((ev) => {
        const row = document.createElement("div");
        row.className = "row-item";
        row.textContent = "#" + ev.run_seq + " " + ev.type + (ev.node_id ? " (" + ev.node_id + ")" : "") + " — " + ev.timestamp;
        box.appendChild(row);
      });
    } else if (tab === "tools") {
      if (!d.tools.length) {
        box.textContent = "No tool operations recorded for this run.";
        return;
      }
      d.tools.forEach((op) => {
        const row = document.createElement("div");
        row.className = "row-item";
        const meta = document.createElement("div");
        meta.className = "row-meta";
        const t = document.createElement("span");
        t.className = "row-title";
        t.textContent = op.tool + " @ " + op.node_id + " (fence " + op.fence + ")";
        const s = document.createElement("span");
        s.className = "row-sub";
        s.textContent = "op=" + op.operation_id.slice(0, 12) + (op.reason ? " • " + op.reason : "");
        meta.appendChild(t);
        meta.appendChild(s);
        row.appendChild(meta);
        row.appendChild(statusPill(op.state));
        box.appendChild(row);
      });
    } else if (tab === "checkpoints") {
      if (!d.checkpoints.length) {
        box.textContent = "No checkpoints captured yet.";
        return;
      }
      d.checkpoints.forEach((cp) => {
        const row = document.createElement("div");
        row.className = "row-item";
        const meta = document.createElement("div");
        meta.className = "row-meta";
        const t = document.createElement("span");
        t.className = "row-title";
        t.textContent = "After " + cp.node_id + " (" + cp.status + ")";
        const s = document.createElement("span");
        s.className = "row-sub";
        s.textContent = "id=" + cp.id.slice(0, 12) + " • states=" + JSON.stringify(cp.step_states);
        meta.appendChild(t);
        meta.appendChild(s);
        const btn = document.createElement("button");
        btn.className = "btn btn-sm";
        btn.textContent = "Fork Run";
        btn.addEventListener("click", async () => {
          try {
            if (!window.confirm("Start a live run from this checkpoint? Remaining steps may execute tools and request approvals.")) return;
            const forked = await api("POST", "/api/v1/checkpoints/" + cp.id + "/fork", undefined, { "Idempotency-Key": randomKey("fork") });
            toast("Forked new run " + forked.id.slice(0, 8), "ok");
            await showRun(forked.id);
          } catch (err) {
            toast(err.message, "err");
          }
        });
        row.appendChild(meta);
        row.appendChild(btn);
        box.appendChild(row);
      });
    } else if (tab === "replay") {
      if (!state.lastReplay || state.lastReplay.run_id !== state.selectedRunId) {
        box.textContent = "Click 'Offline Replay' above to run a zero-side-effect deterministic replay.";
        return;
      }
      const rep = state.lastReplay;
      const summary = document.createElement("div");
      summary.className = "toolbar";
      summary.appendChild(statusPill(rep.comparison));
      const info = document.createElement("span");
      info.className = "muted small";
      info.textContent = "Steps replayed: " + rep.steps_replayed + " • Side effects suppressed: " + rep.side_effects_suppressed;
      summary.appendChild(info);
      box.appendChild(summary);

      const tbl = document.createElement("table");
      tbl.className = "diff-table";
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      ["Node", "Recorded", "Replayed", "Match"].forEach((h) => {
        const th = document.createElement("th");
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      rep.diffs.forEach((df) => {
        const tr = document.createElement("tr");
        [df.node_id, df.recorded_status || "-", df.replayed_status || "-", df.reason || (df.matched ? "MATCH" : "DIFF")].forEach((val) => {
          const td = document.createElement("td");
          td.textContent = val;
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      box.appendChild(tbl);
    } else if (tab === "waterfall") {
      const spans = d.traces || [];
      if (!spans.length) {
        box.textContent = "No trace spans recorded for this run.";
        return;
      }
      const minT = Math.min.apply(null, spans.map((s) => s.started_at));
      const maxT = Math.max.apply(null, spans.map((s) => s.ended_at));
      const total = Math.max(1, maxT - minT);
      spans.forEach((sp) => {
        const row = document.createElement("div");
        row.className = "waterfall-row";
        const lbl = document.createElement("span");
        lbl.textContent = "[" + sp.kind + "] " + sp.name;
        const track = document.createElementNS(SVG_NS, "svg");
        track.setAttribute("viewBox", "0 0 100 14");
        track.setAttribute("preserveAspectRatio", "none");
        track.setAttribute("class", "waterfall-track");
        const bar = document.createElementNS(SVG_NS, "rect");
        const leftPct = Math.round(((sp.started_at - minT) / total) * 100);
        const widthPct = Math.max(2, Math.round((Math.max(1, sp.duration_ms) / total) * 100));
        bar.setAttribute("x", String(leftPct));
        bar.setAttribute("y", "2");
        bar.setAttribute("width", String(Math.min(100 - leftPct, widthPct)));
        bar.setAttribute("height", "10");
        bar.setAttribute("rx", "2");
        bar.setAttribute("fill", sp.status === "error" ? "#ef4444" : "#3b82f6");
        track.appendChild(bar);
        const dur = document.createElement("span");
        dur.className = "muted";
        dur.textContent = sp.duration_ms + "ms";
        row.appendChild(lbl);
        row.appendChild(track);
        row.appendChild(dur);
        box.appendChild(row);
      });
    }
  }

  let runTimer;
  let inspection = 0;
  async function inspectRun(runId, poll = 0) {
    clearTimeout(runTimer);
    const request = ++inspection;
    try {
      const run = await api("GET", "/api/v1/runs/" + runId);
      if (request !== inspection || currentTab !== "runs" || runId !== state.selectedRunId) return;
      if (poll && poll < 15 && ["running", "queued"].includes(run.status) &&
          run.status === state.selectedRunData?.run.status) {
        runTimer = setTimeout(() => inspectRun(runId, poll + 1), 1000);
        return;
      }
      const [steps, events, tools, checkpoints, traces] = await Promise.all([
        api("GET", "/api/v1/runs/" + runId + "/steps"),
        api("GET", "/api/v1/runs/" + runId + "/events"),
        api("GET", "/api/v1/runs/" + runId + "/tools"),
        api("GET", "/api/v1/runs/" + runId + "/checkpoints"),
        api("GET", "/api/v1/traces?run_id=" + runId),
      ]);
      const wf = await api("GET", "/api/v1/workflows/" + run.workflow_id + "/revisions/" + run.revision);
      if (request !== inspection || currentTab !== "runs" || runId !== state.selectedRunId) return;
      const active = ["running", "queued"].includes(run.status);
      $("review-run-btn").classList.toggle("hidden", run.status !== "waiting_approval");
      $("export-otlp-btn").disabled = false;
      $("flight-recorder-btn").disabled = false;
      $("replay-run-btn").disabled = active || run.status === "waiting_approval";
      $("cancel-run-btn").disabled = !active && run.status !== "waiting_approval";
      if (active && poll < 15) {
        runTimer = setTimeout(() => inspectRun(runId, poll + 1), 1000);
      } else if (poll) {
        refreshRuns().catch(err => toast(err.message, "err"));
      }
      state.selectedRunData = { run, steps, events, tools, checkpoints, traces, spec: wf.spec };
      $("selected-run-title").textContent = run.workflow_id + " (" + run.id.slice(0, 8) + ") — " + run.status;
      renderRunMiniDag(wf.spec, steps);
      renderRunSubpanel();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function refreshWorkflows() {
    const wfs = await api("GET", "/api/v1/workflows");
    state.workflows = wfs;
    const list = $("workflows-list");
    list.textContent = "";
    const evalSel = $("eval-workflow-select");
    const schedSel = $("sched-workflow-select");
    const selected = [evalSel.value, schedSel.value];
    evalSel.textContent = "";
    schedSel.textContent = "";

    wfs.forEach((w) => {
      const val = w.workflow_id + "|" + w.revision;
      const lbl = w.workflow_id + " (" + w.revision.slice(0, 10) + ")";
      [evalSel, schedSel].forEach((sel) => {
        const o = document.createElement("option");
        o.value = val;
        o.textContent = lbl;
        sel.appendChild(o);
      });

      const row = document.createElement("div");
      row.className = "row-item";
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const t = document.createElement("span");
      t.className = "row-title";
      t.textContent = w.workflow_id;
      const s = document.createElement("span");
      s.className = "row-sub";
      s.textContent = w.revision.slice(0, 12) + " • " + w.node_count + " nodes";
      meta.appendChild(t);
      meta.appendChild(s);
      const actions = document.createElement("div");
      actions.className = "toolbar";
      const loadBtn = document.createElement("button");
      loadBtn.className = "btn btn-sm";
      loadBtn.textContent = "Load";
      loadBtn.addEventListener("click", async () => {
        const full = await api("GET", "/api/v1/workflows/" + w.workflow_id + "/revisions/" + w.revision);
        $("wf-id").value = full.workflow_id;
        state.positions = computeAutoLayout(full.spec);
        state.selectedNodeId = null;
        writeEditorSpec(full.spec);
        toast("Loaded " + full.workflow_id, "ok");
      });
      const expBtn = document.createElement("button");
      expBtn.className = "btn btn-sm";
      expBtn.textContent = "Export";
      expBtn.addEventListener("click", async () => {
        try {
          const bundle = await api("GET", "/api/v1/workflows/" + w.workflow_id + "/revisions/" + w.revision + "/export");
          const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = w.workflow_id + "-" + w.revision.slice(0, 10) + ".bundle.json";
          a.click();
          URL.revokeObjectURL(url);
          toast("Exported portable workflow bundle", "ok");
        } catch (err) { toast(err.message, "err"); }
      });
      actions.append(loadBtn, expBtn);
      row.appendChild(meta);
      row.appendChild(actions);
      list.appendChild(row);
    });
    [evalSel, schedSel].forEach((sel, i) => {
      if (Array.from(sel.options).some(o => o.value === selected[i])) sel.value = selected[i];
    });
    if (!wfs.length) list.textContent = "Publish a revision to reuse it here.";
  }

  async function refreshOverview() {
    const [metrics, tools, runs] = await Promise.all([
      api("GET", "/api/v1/metrics"),
      api("GET", "/api/v1/tools"),
      api("GET", "/api/v1/runs?limit=10"),
    ]);
    const pendingAppr = (metrics.approvals_by_status && metrics.approvals_by_status.pending) || 0;
    const badge = $("nav-approval-badge");
    badge.textContent = String(pendingAppr);
    if (pendingAppr > 0) badge.classList.remove("hidden");
    else badge.classList.add("hidden");

    const outcomes = $("outcomes");
    outcomes.replaceChildren();
    outcomes.classList.remove("hidden");
    const heading = document.createElement("h3");
    heading.textContent = "Run outcomes";
    outcomes.append(heading);
    if (metrics.runs_total) {
      const strip = document.createElementNS(SVG_NS, "svg");
      strip.setAttribute("viewBox", "0 0 100 1");
      strip.setAttribute("preserveAspectRatio", "none");
      strip.setAttribute("aria-hidden", "true");
      const legend = document.createElement("div");
      legend.className = "toolbar";
      let offset = 0;
      Object.entries(metrics.runs_by_status).sort().forEach(([status, total]) => {
        if (!total) return;
        const badge = statusPill(status);
        badge.textContent += "  ·  " + total;
        legend.append(badge);
        const chunk = document.createElementNS(SVG_NS, "rect");
        chunk.setAttribute("class", badge.className);
        chunk.setAttribute("fill", "currentColor");
        chunk.setAttribute("x", String(offset));
        const width = total / metrics.runs_total * 100;
        chunk.setAttribute("width", String(width));
        chunk.setAttribute("height", "1");
        strip.append(chunk);
        offset += width;
      });
      outcomes.append(strip, legend);
    } else {
      const msg = document.createElement("div");
      msg.className = "toolbar";
      const txt = document.createElement("span");
      txt.textContent = "Ready for a first zero-credit run. Run the bundled offline checklist or open the studio.";
      const quickBtn = document.createElement("button");
      quickBtn.id = "quick-offline-demo";
      quickBtn.className = "btn btn-primary btn-sm";
      quickBtn.textContent = "Run Offline Demo Now";
      quickBtn.addEventListener("click", async () => {
        quickBtn.disabled = true;
        try {
          const rev = await api("POST", "/api/v1/workflows/release-review/revisions", TEMPLATES.release_review);
          const run = await api("POST", "/api/v1/runs", { workflow_id: "release-review", revision: rev.revision }, { "Idempotency-Key": randomKey("demo") });
          toast("Started offline demo run " + run.id.slice(0, 8), "ok");
          await showRun(run.id);
        } catch (err) { toast(err.message, "err"); }
        finally { quickBtn.disabled = false; }
      });
      msg.append(txt, quickBtn);
      outcomes.append(msg);
    }

    const grid = $("metrics-grid");
    grid.textContent = "";
    const kpis = [
      ["Total Runs", metrics.runs_total, "Succeeded: " + ((metrics.runs_by_status && metrics.runs_by_status.succeeded) || 0)],
      ["Step Attempts", metrics.step_attempts_total, "Avg: " + (metrics.avg_step_duration_ms !== null ? metrics.avg_step_duration_ms + "ms" : "n/a")],
      ["Tool Operations", metrics.tool_operations_total, "Succeeded: " + ((metrics.tool_operations_by_state && metrics.tool_operations_by_state.succeeded) || 0)],
      ["Pending Approvals", pendingAppr, "Artifacts: " + metrics.artifacts_total],
      ["Evaluation Runs", metrics.eval_runs_total, "Model tokens: " + metrics.model_charged_tokens],
    ];
    kpis.forEach(([title, val, sub]) => {
      const card = document.createElement("div");
      card.className = "card";
      const h = document.createElement("h3");
      h.textContent = title;
      const v = document.createElement("div");
      v.className = "kpi-val";
      v.textContent = String(val);
      const s = document.createElement("div");
      s.className = "kpi-sub";
      s.textContent = sub;
      card.appendChild(h);
      card.appendChild(v);
      card.appendChild(s);
      grid.appendChild(card);
    });

    $("tools-count").textContent = String(tools.length);
    const tList = $("tools-list");
    tList.textContent = "";
    tools.forEach((t) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const nm = document.createElement("span");
      nm.className = "row-title";
      nm.textContent = t.name;
      const sb = document.createElement("span");
      sb.className = "row-sub";
      sb.textContent = t.effect + " • " + t.digest.slice(0, 12);
      meta.appendChild(nm);
      meta.appendChild(sb);
      row.appendChild(meta);
      row.appendChild(statusPill(t.enabled ? "active" : "disabled"));
      tList.appendChild(row);
    });

    $("overview-runs-count").textContent = String(runs.length);
    const rList = $("overview-runs-list");
    rList.textContent = runs.length ? "" : "No runs yet.";
    runs.forEach((r) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const nm = document.createElement("span");
      nm.className = "row-title";
      nm.textContent = r.workflow_id;
      const sb = document.createElement("span");
      sb.className = "row-sub";
      sb.textContent = r.id.slice(0, 12);
      meta.appendChild(nm);
      meta.appendChild(sb);
      row.appendChild(meta);
      row.appendChild(statusPill(r.status));
      const inspect = document.createElement("button");
      inspect.className = "btn btn-sm";
      inspect.textContent = "Inspect";
      inspect.addEventListener("click", () => showRun(r.id));
      row.append(inspect);
      rList.appendChild(row);
    });
  }

  async function refreshRuns() {
    const runs = await api("GET", "/api/v1/runs?limit=50");
    state.runs = runs;
    const filter = $("runs-status-filter").value;
    const filtered = filter ? runs.filter((r) => r.status === filter) : runs;
    $("runs-count").textContent = String(filtered.length);
    const list = $("runs-list");
    list.textContent = "";
    if (!filtered.length) list.textContent = "No matching runs in the latest 50.";
    filtered.forEach((r) => {
      const row = document.createElement("div");
      row.className = "row-item" + (state.selectedRunId === r.id ? " selected" : "");
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const t = document.createElement("span");
      t.className = "row-title";
      t.textContent = r.workflow_id;
      const s = document.createElement("span");
      s.className = "row-sub";
      s.textContent = r.id.slice(0, 12);
      meta.appendChild(t);
      meta.appendChild(s);
      const right = document.createElement("div");
      right.className = "toolbar";
      right.appendChild(statusPill(r.status));
      const btn = document.createElement("button");
      btn.className = "btn btn-sm";
      btn.textContent = "Inspect";
      btn.addEventListener("click", () => showRun(r.id));
      right.appendChild(btn);
      row.appendChild(meta);
      row.appendChild(right);
      list.appendChild(row);
    });
  }

  async function refreshApprovals() {
    const statusFilter = $("approvals-filter").value;
    const path = statusFilter ? "/api/v1/approvals?status=" + statusFilter : "/api/v1/approvals";
    const [apprs, arts] = await Promise.all([api("GET", path), api("GET", "/api/v1/artifacts")]);
    $("approvals-count").textContent = String(apprs.length);
    if (!statusFilter || statusFilter === "pending") {
      const pending = apprs.filter(a => a.status === "pending").length;
      $("nav-approval-badge").textContent = String(pending);
      $("nav-approval-badge").classList.toggle("hidden", !pending);
    }
    const aList = $("approvals-list");
    aList.textContent = apprs.length ? "" : "No approvals match this filter.";
    apprs.forEach((a) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const t = document.createElement("span");
      t.className = "row-title";
      t.textContent = a.action + " @ " + a.node_id;
      const s = document.createElement("span");
      s.className = "row-sub";
      s.textContent = "run " + a.run_id.slice(0, 10) + (a.reason ? " • " + a.reason : "");
      meta.appendChild(t);
      meta.appendChild(s);
      row.appendChild(meta);
      const right = document.createElement("div");
      right.className = "toolbar";
      right.appendChild(statusPill(a.status));
      if (a.status === "pending") {
        const reasonIn = document.createElement("input");
        reasonIn.type = "text";
        reasonIn.placeholder = "Optional reason";
        reasonIn.setAttribute("aria-label", "Decision reason for " + a.node_id);
        const okBtn = document.createElement("button");
        okBtn.className = "btn btn-ok btn-sm";
        okBtn.textContent = "Approve";
        okBtn.addEventListener("click", async () => {
          try {
            await api("POST", "/api/v1/approvals/" + a.id + "/decision", {
              decision: "approve",
              reason: reasonIn.value.trim() || undefined,
            });
            toast("Approval granted", "ok");
            await refreshApprovals();
          } catch (err) { toast(err.message, "err"); }
        });
        const noBtn = document.createElement("button");
        noBtn.className = "btn btn-danger btn-sm";
        noBtn.textContent = "Deny";
        noBtn.addEventListener("click", async () => {
          try {
            await api("POST", "/api/v1/approvals/" + a.id + "/decision", {
              decision: "deny",
              reason: reasonIn.value.trim() || undefined,
            });
            toast("Approval denied", "ok");
            await refreshApprovals();
          } catch (err) { toast(err.message, "err"); }
        });
        right.appendChild(reasonIn);
        right.appendChild(okBtn);
        right.appendChild(noBtn);
      }
      row.appendChild(right);
      aList.appendChild(row);
    });

    const artList = $("artifacts-list");
    artList.textContent = arts.length ? "" : "Approved reports will appear here.";
    arts.forEach((art) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const t = document.createElement("span");
      t.className = "row-title";
      t.textContent = art.name;
      const s = document.createElement("span");
      s.className = "row-sub";
      s.textContent = art.size_bytes + " B • sha256:" + art.sha256.slice(0, 12);
      meta.appendChild(t);
      meta.appendChild(s);
      const btn = document.createElement("button");
      btn.className = "btn btn-sm";
      btn.textContent = "View";
      btn.addEventListener("click", async () => {
        const full = await api("GET", "/api/v1/artifacts/" + art.id);
        state.selectedArtifact = full;
        $("copy-artifact-btn").classList.remove("hidden");
        $("artifact-detail").textContent = JSON.stringify(full, null, 2);
      });
      row.appendChild(meta);
      row.appendChild(btn);
      artList.appendChild(row);
    });
  }

  async function refreshObservability() {
    const [evals, traces] = await Promise.all([api("GET", "/api/v1/evals/runs"), api("GET", "/api/v1/traces")]);
    const eList = $("evals-list");
    eList.textContent = "";
    const baseSel = $("eval-baseline-select");
    const candSel = $("eval-candidate-select");
    baseSel.textContent = "";
    candSel.textContent = "";

    evals.forEach((e) => {
      [baseSel, candSel].forEach((sel) => {
        const o = document.createElement("option");
        o.value = e.id;
        o.textContent = e.suite_name + " (" + e.score + ")";
        sel.appendChild(o);
      });
      const row = document.createElement("div");
      row.className = "row-item";
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const t = document.createElement("span");
      t.className = "row-title";
      t.textContent = e.suite_name;
      const s = document.createElement("span");
      s.className = "row-sub";
      s.textContent = e.workflow_id + " • " + e.passed_cases + "/" + e.total_cases + " passed";
      meta.appendChild(t);
      meta.appendChild(s);
      row.appendChild(meta);
      row.appendChild(statusPill(e.score === 1 ? "ok" : "warn"));
      eList.appendChild(row);
    });

    $("traces-count").textContent = String(traces.length);
    const trList = $("traces-list");
    trList.textContent = "";
    traces.slice(0, 60).forEach((sp) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const t = document.createElement("span");
      t.className = "row-title";
      t.textContent = "[" + sp.kind + "] " + sp.name;
      const s = document.createElement("span");
      s.className = "row-sub";
      s.textContent = "trace=" + sp.trace_id.slice(0, 10) + " • " + sp.duration_ms + "ms";
      meta.appendChild(t);
      meta.appendChild(s);
      row.appendChild(meta);
      row.appendChild(statusPill(sp.status));
      trList.appendChild(row);
    });
  }

  async function refreshGateway() {
    const banner = $("gateway-state-banner");
    const bBox = $("gateway-budget-box");
    const aBox = $("gateway-analytics-box");
    const rList = $("gateway-routes-list");
    const hList = $("gateway-health-list");
    const pList = $("gw-presets-list");
    const routeSel = $("gw-explain-route");
    bBox.textContent = "";
    aBox.textContent = "";
    rList.textContent = "";
    hList.textContent = "";
    pList.textContent = "";
    routeSel.textContent = "";

    // Always load static local/free provider presets (works even if --enable-gateway is off).
    try {
      const presets = await api("GET", "/api/v1/models/presets");
      presets.forEach((pr) => {
        const row = document.createElement("div");
        row.className = "row-item";
        const meta = document.createElement("div");
        meta.className = "row-meta";
        const t = document.createElement("span");
        t.className = "row-title";
        t.textContent = pr.name + " (" + pr.family + " · " + pr.tier + ")";
        const s = document.createElement("span");
        s.className = "row-sub";
        s.textContent = pr.example_model + " — " + pr.notes;
        meta.append(t, s);
        const right = document.createElement("div");
        right.className = "toolbar";
        right.appendChild(statusPill(pr.local ? "ready" : pr.tier));
        const cpBtn = document.createElement("button");
        cpBtn.className = "btn btn-sm";
        cpBtn.textContent = "Copy JSON";
        cpBtn.addEventListener("click", async () => {
          try {
            await navigator.clipboard.writeText(JSON.stringify(pr.example_config, null, 2));
            toast("Copied " + pr.id + " config snippet", "ok");
          } catch (_) {
            $("gw-estimate-out").textContent = JSON.stringify(pr.example_config, null, 2);
            toast("Shown " + pr.id + " config snippet below", "ok");
          }
        });
        right.appendChild(cpBtn);
        row.append(meta, right);
        pList.appendChild(row);
      });
    } catch (_) {
      pList.textContent = "Connect to browse local and free-tier provider presets.";
    }

    try {
      const [routes, budget, health, analytics] = await Promise.all([
        api("GET", "/api/v1/models/routes"),
        api("GET", "/api/v1/models/budget"),
        api("GET", "/api/v1/models/health"),
        api("GET", "/api/v1/models/analytics"),
      ]);
      state.gatewayRoutes = routes;
      $("gw-explain-btn").disabled = false;
      $("discover-models-btn").disabled = false;
      banner.textContent = "Model Gateway active (" + routes.length + " operator routes configured). Unknown pricing is never treated as free.";

      const bars = [
        ["Calls", budget.charged_calls, budget.charged_calls + budget.remaining_calls],
        ["Tokens", budget.charged_tokens, budget.charged_tokens + budget.remaining_tokens],
      ];
      if (budget.cost_capped && budget.charged_nanos !== null && budget.remaining_nanos !== null) {
        bars.push(["Budget (nanos)", budget.charged_nanos, budget.charged_nanos + budget.remaining_nanos]);
      }
      bars.forEach(([label, used, total]) => {
        const pct = total > 0 ? Math.min(100, Math.round((used / total) * 100)) : 0;
        const wrap = document.createElement("div");
        const txt = document.createElement("div");
        txt.className = "small muted";
        txt.textContent = label + ": " + used + " / " + total + " (" + pct + "%)";
        const track = document.createElementNS(SVG_NS, "svg");
        track.setAttribute("viewBox", "0 0 100 10");
        track.setAttribute("preserveAspectRatio", "none");
        track.setAttribute("class", "progress-wrap");
        const fill = document.createElementNS(SVG_NS, "rect");
        fill.setAttribute("x", "0");
        fill.setAttribute("y", "0");
        fill.setAttribute("width", String(pct));
        fill.setAttribute("height", "10");
        fill.setAttribute("rx", "5");
        fill.setAttribute("fill", pct >= 85 ? "#f59e0b" : "#3b82f6");
        track.appendChild(fill);
        wrap.appendChild(txt);
        wrap.appendChild(track);
        bBox.appendChild(wrap);
      });

      const strip = document.createElement("div");
      strip.className = "stat-strip";
      [
        "Requests: " + analytics.total_requests,
        "Fallbacks: " + analytics.fallback_requests,
        "Rate limits: " + analytics.rate_limited_attempts,
        "Tokens: " + analytics.total_tokens,
        "Cost USD: " + (analytics.cost_usd ?? "unpriced"),
      ].forEach((txt) => {
        const chip = document.createElement("span");
        chip.className = "stat-chip";
        chip.textContent = txt;
        strip.appendChild(chip);
      });
      aBox.appendChild(strip);

      routes.forEach((rt) => {
        const opt = document.createElement("option");
        opt.value = rt.name + "|" + rt.classification;
        opt.textContent = rt.name + " (" + rt.classification + " · default:" + rt.default_mode + ")";
        routeSel.appendChild(opt);

        const row = document.createElement("div");
        row.className = "row-item";
        const meta = document.createElement("div");
        meta.className = "row-meta";
        const t = document.createElement("span");
        t.className = "row-title";
        t.textContent = rt.name + " (" + rt.classification + ", " + rt.default_mode + ", " + rt.timeout_seconds + "s)";
        const s = document.createElement("span");
        s.className = "row-sub";
        s.textContent = rt.candidates.map((c) => c.provider + ":" + c.model + (c.is_free ? " [FREE]" : "")).join(" -> ");
        meta.append(t, s);
        row.appendChild(meta);
        rList.appendChild(row);
      });

      health.forEach((h) => {
        const row = document.createElement("div");
        row.className = "row-item";
        const meta = document.createElement("div");
        meta.className = "row-meta";
        const t = document.createElement("span");
        t.className = "row-title";
        t.textContent = h.provider + " (" + h.family + " · " + h.model + ")";
        const s = document.createElement("span");
        s.className = "row-sub";
        s.textContent = [
          "tier=" + h.tier,
          h.is_free ? "free" : "priced/unpriced",
          "rpm=" + h.recent_rpm + (h.rpm_limit ? "/" + h.rpm_limit : ""),
          "429s=" + h.rate_limit_hits,
          h.cooldown_remaining_seconds ? "cooldown=" + h.cooldown_remaining_seconds + "s" : "",
        ].filter(Boolean).join(" · ");
        meta.append(t, s);
        row.append(meta, statusPill(h.status));
        hList.appendChild(row);
      });
    } catch (_) {
      state.gatewayRoutes = [];
      $("gw-explain-btn").disabled = true;
      $("discover-models-btn").disabled = true;
      banner.textContent = "Model Gateway is disabled on this server. Restart with --enable-gateway and a private gateway.json to activate live routing; token estimation and provider presets below remain available.";
    }
  }

  async function refreshSchedulesAndMemory() {
    const [scheds, mems, idx] = await Promise.all([
      api("GET", "/api/v1/schedules"),
      api("GET", "/api/v1/memory"),
      api("GET", "/api/v1/memory/index/status"),
    ]);
    $("mem-index-pill").textContent = "Qdrant: " + (idx.enabled ? "enabled (pending " + idx.pending + ")" : "disabled");

    const sList = $("schedules-list");
    sList.textContent = "";
    scheds.forEach((s) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const t = document.createElement("span");
      t.className = "row-title";
      t.textContent = s.name;
      const sb = document.createElement("span");
      sb.className = "row-sub";
      sb.textContent = (s.cron ? "cron: " + s.cron : "every " + s.interval_seconds + "s") + " • runs=" + s.run_count;
      meta.appendChild(t);
      meta.appendChild(sb);
      const actions = document.createElement("div");
      actions.className = "toolbar";
      actions.appendChild(statusPill(s.status));
      if (s.status === "active" || s.status === "paused") {
        const trig = document.createElement("button");
        trig.className = "btn btn-sm";
        trig.textContent = "Run Now";
        trig.addEventListener("click", async () => {
          try {
            const run = await api("POST", "/api/v1/schedules/" + s.id + "/trigger");
            toast("Triggered run " + run.id.slice(0, 8), "ok");
            await Promise.all([refreshSchedulesAndMemory(), refreshRuns()]);
          } catch (err) { toast(err.message, "err"); }
        });
        actions.appendChild(trig);
        const toggle = document.createElement("button");
        toggle.className = "btn btn-sm";
        toggle.textContent = s.status === "active" ? "Pause" : "Resume";
        toggle.addEventListener("click", async () => {
          const act = s.status === "active" ? "pause" : "resume";
          await api("POST", "/api/v1/schedules/" + s.id + "/" + act);
          await refreshSchedulesAndMemory();
        });
        actions.appendChild(toggle);
        const cancel = document.createElement("button");
        cancel.className = "btn btn-danger btn-sm";
        cancel.textContent = "Cancel";
        cancel.addEventListener("click", async () => {
          await api("POST", "/api/v1/schedules/" + s.id + "/cancel");
          await refreshSchedulesAndMemory();
        });
        actions.appendChild(cancel);
      }
      row.appendChild(meta);
      row.appendChild(actions);
      sList.appendChild(row);
    });

    renderMemoryList(mems);
  }

  function renderMemoryList(items) {
    const list = $("mem-list");
    list.textContent = "";
    items.forEach((m) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const t = document.createElement("span");
      t.className = "row-title";
      t.textContent = m.content;
      const s = document.createElement("span");
      s.className = "row-sub";
      s.textContent = "source=" + m.source + " • rev=" + m.revision + (m.indexable ? " • indexable" : "");
      meta.appendChild(t);
      meta.appendChild(s);
      const del = document.createElement("button");
      del.className = "btn btn-danger btn-sm";
      del.textContent = "Delete";
      del.addEventListener("click", async () => {
        try {
          await api("DELETE", "/api/v1/memory/" + m.id, undefined, { "If-Match": '"' + m.revision + '"' });
          toast("Deleted memory record", "ok");
          await refreshSchedulesAndMemory();
        } catch (err) { toast(err.message, "err"); }
      });
      row.appendChild(meta);
      row.appendChild(del);
      list.appendChild(row);
    });
  }

  async function refreshSecurity() {
    const [status, policy, mcps] = await Promise.all([
      api("GET", "/api/v1/sandbox/status"),
      api("GET", "/api/v1/sandbox/policy"),
      api("GET", "/api/v1/mcp/servers"),
    ]);
    $("sandbox-box").textContent = JSON.stringify({ status, policy }, null, 2);
    const mList = $("mcp-servers-list");
    mList.textContent = "";
    if (!mcps.length) {
      mList.textContent = "No external MCP client servers activated (--enable-mcp with mcp.json).";
      return;
    }
    mcps.forEach((srv) => {
      const row = document.createElement("div");
      row.className = "row-item";
      const meta = document.createElement("div");
      meta.className = "row-meta";
      const t = document.createElement("span");
      t.className = "row-title";
      t.textContent = srv.name + " (" + srv.transport + ")";
      const s = document.createElement("span");
      s.className = "row-sub";
      s.textContent = "tools: " + srv.tools.map((x) => x.name).join(", ");
      meta.appendChild(t);
      meta.appendChild(s);
      row.appendChild(meta);
      row.appendChild(statusPill(srv.enabled ? "active" : "disabled"));
      mList.appendChild(row);
    });
  }

  let currentTab = "overview";
  let loading = 0;
  const loaders = {
    overview: refreshOverview,
    editor: refreshWorkflows,
    runs: () => Promise.all([refreshRuns(), state.selectedRunId && inspectRun(state.selectedRunId)]),
    approvals: refreshApprovals,
    observability: () => Promise.all([refreshWorkflows(), refreshObservability()]),
    gateway: refreshGateway,
    schedules: () => Promise.all([refreshWorkflows(), refreshSchedulesAndMemory()]),
    security: refreshSecurity,
  };

  async function refreshActive() {
    if (!state.connected) return;
    const panel = $("tab-" + currentTab);
    loading++;
    panel.setAttribute("aria-busy", "true");
    try {
      await loaders[currentTab]();
    } catch (err) {
      toast(err.message, "err");
    } finally {
      loading--;
      panel.removeAttribute("aria-busy");
    }
  }

  function openTab(tab) {
    currentTab = tab;
    clearTimeout(runTimer);
    document.querySelectorAll(".nav-item").forEach((item) => {
      const selected = item.dataset.tab === tab;
      item.classList.toggle("active", selected);
      if (selected) item.setAttribute("aria-current", "page");
      else item.removeAttribute("aria-current");
    });
    document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + tab));
    window.scrollTo(0, 0);
    return refreshActive();
  }

  function showRun(runId) {
    state.selectedRunId = runId;
    state.selectedRunData = null;
    state.lastDiagnosis = null;
    $("replay-run-btn").disabled = $("cancel-run-btn").disabled = $("export-otlp-btn").disabled = $("flight-recorder-btn").disabled = true;
    $("selected-run-title").textContent = "Loading run…";
    $("run-dag-canvas").replaceChildren();
    $("review-run-btn").classList.add("hidden");
    $("runs-status-filter").value = "";
    document.querySelector('[data-subtab="steps"]').click();
    return openTab("runs");
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => openTab(btn.dataset.tab));
  });
  $("open-studio").addEventListener("click", () => openTab("editor"));
  $("review-run-btn").addEventListener("click", () => {
    $("approvals-filter").value = "pending";
    openTab("approvals");
  });

  document.querySelectorAll(".subtab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".subtab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.selectedSubtab = btn.dataset.subtab;
      renderRunSubpanel();
    });
  });

  $("connect-btn").addEventListener("click", async () => {
    if (state.connected) {
      state.token = "";
      location.reload();
      return;
    }
    $("connect-btn").disabled = true;
    state.token = $("token-input").value.trim();
    $("token-input").value = "";
    try {
      const ws = await api("GET", "/api/v1/workspaces/local");
      state.connected = true;
      $("conn-status").textContent = "Workspace: " + ws.id;
      $("conn-status").className = "pill pill-ok";
      toast("Connected to AgentOS (" + ws.id + ")", "ok");
      $("token-input").classList.add("hidden");
      $("connect-guide").classList.add("hidden");
      $("connect-btn").textContent = "Disconnect";
      $("connect-btn").className = "btn";
      await refreshActive();
    } catch (err) {
      state.token = "";
      state.connected = false;
      $("conn-status").textContent = "Auth failed";
      $("conn-status").className = "pill pill-err";
      toast(err.message, "err");
    } finally {
      $("connect-btn").disabled = false;
    }
  });
  $("token-input").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") $("connect-btn").click();
  });

  $("auto-refresh-toggle").addEventListener("change", () => {
    if (state.autoTimer) { clearInterval(state.autoTimer); state.autoTimer = null; }
    if ($("auto-refresh-toggle").checked) {
      state.autoTimer = setInterval(() => {
        if (loading || document.hidden || document.activeElement.matches("input,textarea,select")) return;
        if (currentTab === "approvals" && document.querySelector("#approvals-list input:not(:placeholder-shown)")) return;
        refreshActive();
      }, 5000);
    }
  });

  // Visual DAG Studio actions
  function loadTemplate(key) {
    const spec = JSON.parse(JSON.stringify(TEMPLATES[key] || TEMPLATES.release_review));
    state.positions = computeAutoLayout(spec);
    state.selectedNodeId = spec.nodes[0] ? spec.nodes[0].id : null;
    writeEditorSpec(spec);
  }

  $("load-template-btn").addEventListener("click", () => loadTemplate($("wf-template").value));
  $("import-bundle-btn").addEventListener("click", () => $("import-bundle-file").click());
  $("import-bundle-file").addEventListener("change", async (ev) => {
    const file = ev.target.files && ev.target.files[0];
    ev.target.value = "";
    if (!file) return;
    try {
      const bundle = JSON.parse(await file.text());
      const res = await api("POST", "/api/v1/workflows/import", bundle);
      $("wf-id").value = res.workflow_id;
      state.positions = computeAutoLayout(res.spec);
      state.selectedNodeId = null;
      writeEditorSpec(res.spec);
      toast("Imported verified bundle " + res.workflow_id + " @ " + res.revision.slice(0, 10), "ok");
      await refreshWorkflows();
    } catch (err) { toast(err.message, "err"); }
  });
  $("wf-json").addEventListener("input", () => { renderDag(); renderNodeInspector(); });
  $("wf-json").addEventListener("keydown", (ev) => {
    if (ev.ctrlKey && ev.key === "Enter") $("validate-wf-btn").click();
  });

  function appendStudioNode(node) {
    const spec = parseEditorSpec();
    if (spec.nodes.length >= 16) return toast("Workflows support up to 16 nodes.", "err");
    spec.nodes.push(node);
    spec.output = node.id;
    state.positions = computeAutoLayout(spec);
    state.selectedNodeId = node.id;
    writeEditorSpec(spec);
  }

  $("add-agent-btn").addEventListener("click", () => appendStudioNode({
    kind: "fixture_agent", id: "agent-" + Date.now().toString().slice(-4), required_terms: ["migration"],
  }));
  $("add-approval-btn").addEventListener("click", () => {
    const spec = parseEditorSpec();
    const prev = spec.output || (spec.nodes[0] && spec.nodes[0].id);
    appendStudioNode({
      kind: "approval", id: "gate-" + Date.now().toString().slice(-4), mode: "durable",
      action: "publish_report", depends_on: prev ? [prev] : [],
    });
  });
  $("add-join-btn").addEventListener("click", () => {
    const spec = parseEditorSpec();
    const ids = (spec.nodes || []).slice(-2).map((n) => n.id);
    appendStudioNode({ kind: "join", id: "join-" + Date.now().toString().slice(-4), depends_on: ids });
  });
  $("add-transform-btn").addEventListener("click", () => {
    const spec = parseEditorSpec();
    const prev = spec.output || (spec.nodes[0] && spec.nodes[0].id);
    appendStudioNode({ kind: "transform", id: "filter-" + Date.now().toString().slice(-4), select: "missing", depends_on: prev ? [prev] : [] });
  });
  $("add-fanout-btn").addEventListener("click", () => {
    const spec = parseEditorSpec();
    const prev = spec.output || (spec.nodes[0] && spec.nodes[0].id);
    appendStudioNode({ kind: "fan_out", id: "fanout-" + Date.now().toString().slice(-4), max_items: 16, depends_on: prev ? [prev] : [] });
  });
  $("auto-layout-btn").addEventListener("click", () => {
    state.positions = computeAutoLayout(parseEditorSpec());
    renderDag();
  });
  $("zoom-in-btn").addEventListener("click", () => { state.zoom = Math.min(1.6, +(state.zoom + 0.15).toFixed(2)); renderDag(); });
  $("zoom-out-btn").addEventListener("click", () => { state.zoom = Math.max(0.6, +(state.zoom - 0.15).toFixed(2)); renderDag(); });
  $("zoom-reset-btn").addEventListener("click", () => { state.zoom = 1; renderDag(); });

  $("delete-node-btn").addEventListener("click", () => {
    if (!state.selectedNodeId) return;
    const spec = parseEditorSpec();
    const target = state.selectedNodeId;
    spec.nodes = spec.nodes.filter((n) => n.id !== target);
    spec.nodes.forEach((n) => {
      if (n.depends_on) n.depends_on = n.depends_on.filter((p) => p !== target);
    });
    if (spec.output === target && spec.nodes.length) spec.output = spec.nodes[spec.nodes.length - 1].id;
    state.selectedNodeId = null;
    writeEditorSpec(spec);
  });

  $("validate-wf-btn").addEventListener("click", async () => {
    try {
      const wfId = workflowId();
      const res = await api("POST", "/api/v1/workflows/" + wfId + "/validate", parseEditorSpec());
      $("wf-feedback").textContent = "Valid " + res.revision.slice(0, 10);
      $("wf-feedback").className = "pill pill-ok";
      toast("Workflow valid: " + res.revision.slice(0, 16), "ok");
    } catch (err) {
      $("wf-feedback").textContent = "Invalid";
      $("wf-feedback").className = "pill pill-err";
      toast(err.message, "err");
    }
  });

  $("publish-only-btn").addEventListener("click", async () => {
    try {
      const wfId = workflowId();
      const res = await api("POST", "/api/v1/workflows/" + wfId + "/revisions", parseEditorSpec());
      toast("Published " + wfId + " @ " + res.revision.slice(0, 12), "ok");
      await refreshWorkflows();
    } catch (err) { toast(err.message, "err"); }
  });

  $("publish-wf-btn").addEventListener("click", async () => {
    $("publish-wf-btn").disabled = true;
    try {
      const wfId = workflowId();
      const rev = await api("POST", "/api/v1/workflows/" + wfId + "/revisions", parseEditorSpec());
      const run = await api("POST", "/api/v1/runs", { workflow_id: wfId, revision: rev.revision }, { "Idempotency-Key": randomKey("run") });
      toast("Submitted run " + run.id.slice(0, 8), "ok");
      await showRun(run.id);
    } catch (err) { toast(err.message, "err"); }
    finally { $("publish-wf-btn").disabled = false; }
  });

  // Runs actions
  $("runs-status-filter").addEventListener("change", refreshRuns);
  $("replay-run-btn").addEventListener("click", async () => {
    if (!state.selectedRunId) return;
    try {
      state.lastReplay = await api("POST", "/api/v1/runs/" + state.selectedRunId + "/replay");
      state.selectedSubtab = "replay";
      document.querySelectorAll(".subtab").forEach((b) => b.classList.toggle("active", b.dataset.subtab === "replay"));
      renderRunSubpanel();
      toast("Offline replay complete (" + state.lastReplay.comparison + ")", "ok");
    } catch (err) { toast(err.message, "err"); }
  });
  $("export-otlp-btn").addEventListener("click", async () => {
    if (!state.selectedRunId) return;
    try {
      const otlp = await api("GET", "/api/v1/traces/" + state.selectedRunId + "/otlp");
      const blob = new Blob([JSON.stringify(otlp, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "trace-" + state.selectedRunId.slice(0, 10) + ".otlp.json";
      a.click();
      URL.revokeObjectURL(url);
      toast("Exported OTLP JSON trace", "ok");
    } catch (err) { toast(err.message, "err"); }
  });
  $("flight-recorder-btn").addEventListener("click", async () => {
    if (!state.selectedRunId) return;
    try {
      const bundle = await api("GET", "/api/v1/runs/" + state.selectedRunId + "/flight-recorder");
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "flight-recorder-" + state.selectedRunId.slice(0, 10) + ".json";
      a.click();
      URL.revokeObjectURL(url);
      toast("Exported flight recorder (sha256 " + bundle.sha256.slice(0, 10) + ")", "ok");
    } catch (err) { toast(err.message, "err"); }
  });
  $("cancel-run-btn").addEventListener("click", async () => {
    if (!state.selectedRunId) return;
    try {
      await api("POST", "/api/v1/runs/" + state.selectedRunId + "/cancel");
      toast("Run cancelled", "ok");
      await Promise.all([refreshRuns(), inspectRun(state.selectedRunId)]);
    } catch (err) { toast(err.message, "err"); }
  });

  // Approvals & Artifacts
  $("approvals-filter").addEventListener("change", refreshApprovals);
  $("copy-artifact-btn").addEventListener("click", async () => {
    if (!state.selectedArtifact) return;
    await navigator.clipboard.writeText(state.selectedArtifact.content || "");
    toast("Copied artifact content", "ok");
  });

  // Evals
  $("eval-cases-json").value = JSON.stringify(DEFAULT_EVAL_CASES, null, 2);
  $("run-eval-btn").addEventListener("click", async () => {
    try {
      const sel = $("eval-workflow-select").value;
      if (!sel) throw new Error("Publish a workflow first");
      const parts = sel.split("|");
      const payload = {
        suite_name: $("eval-suite-name").value.trim() || "suite",
        workflow_id: parts[0],
        revision: parts[1],
        cases: JSON.parse($("eval-cases-json").value),
      };
      const res = await api("POST", "/api/v1/evals/runs", payload);
      toast("Eval completed: score " + res.score, "ok");
      await Promise.all([refreshObservability(), refreshOverview()]);
    } catch (err) { toast(err.message, "err"); }
  });
  $("compare-eval-btn").addEventListener("click", async () => {
    try {
      const b = $("eval-baseline-select").value;
      const c = $("eval-candidate-select").value;
      const diff = await api("GET", "/api/v1/evals/compare?baseline=" + b + "&candidate=" + c);
      $("eval-compare-out").textContent = JSON.stringify(diff, null, 2);
    } catch (err) { toast(err.message, "err"); }
  });

  // Schedules, Memory & State
  $("create-sched-btn").addEventListener("click", async () => {
    try {
      const sel = $("sched-workflow-select").value;
      if (!sel) throw new Error("Publish a workflow first");
      const parts = sel.split("|");
      const body = {
        name: $("sched-name").value.trim(),
        workflow_id: parts[0],
        revision: parts[1],
      };
      if ($("sched-mode").value === "cron") body.cron = $("sched-cadence").value.trim();
      else body.interval_seconds = Number($("sched-cadence").value.trim());
      if ($("sched-max-runs").value) body.max_runs = Number($("sched-max-runs").value);
      await api("POST", "/api/v1/schedules", body);
      toast("Schedule created", "ok");
      await refreshSchedulesAndMemory();
    } catch (err) { toast(err.message, "err"); }
  });
  $("mem-create-btn").addEventListener("click", async () => {
    try {
      const body = {
        content: $("mem-content").value.trim(),
        source: $("mem-source").value.trim() || "dashboard",
        indexable: $("mem-indexable").checked,
      };
      if ($("mem-ttl").value) body.ttl_seconds = Number($("mem-ttl").value);
      await api("POST", "/api/v1/memory", body);
      $("mem-content").value = "";
      toast("Memory record stored", "ok");
      await refreshSchedulesAndMemory();
    } catch (err) { toast(err.message, "err"); }
  });
  $("mem-search-btn").addEventListener("click", async () => {
    try {
      const q = $("mem-query").value.trim();
      if (!q) { await refreshSchedulesAndMemory(); return; }
      const res = await api("POST", "/api/v1/memory/search", { query: q, mode: $("mem-mode").value, limit: 10 });
      renderMemoryList(res.items);
      toast("Found " + res.items.length + " matches (" + res.mode + (res.degraded ? ", degraded" : "") + ")", "ok");
    } catch (err) { toast(err.message, "err"); }
  });
  $("state-load-btn").addEventListener("click", async () => {
    const sid = $("state-session-id").value.trim();
    try {
      const [cur, hist] = await Promise.all([
        api("GET", "/api/v1/state/" + sid),
        api("GET", "/api/v1/state/" + sid + "/history"),
      ]);
      state.lastSessionRev = cur.revision;
      $("state-output").textContent = JSON.stringify({ current: cur, history: hist }, null, 2);
    } catch (err) {
      state.lastSessionRev = 0;
      $("state-output").textContent = "No existing session (" + err.message + "). Apply a patch to initialize revision 1.";
    }
  });
  $("state-patch-btn").addEventListener("click", async () => {
    const sid = $("state-session-id").value.trim();
    const changes = {};
    if ($("state-topic").value.trim()) changes.topic = $("state-topic").value.trim();
    if ($("state-summary").value.trim()) changes.summary = $("state-summary").value.trim();
    if ($("state-cursor").value.trim()) changes.cursor = $("state-cursor").value.trim();
    try {
      const next = await api("PATCH", "/api/v1/state/" + sid, {
        expected_revision: state.lastSessionRev,
        changes,
        merge_disjoint: true,
      });
      state.lastSessionRev = next.revision;
      $("state-output").textContent = JSON.stringify(next, null, 2);
      toast("Session updated to rev " + next.revision, "ok");
    } catch (err) { toast(err.message, "err"); }
  });

  // Model Gateway Studio actions
  $("gw-explain-btn").addEventListener("click", async () => {
    try {
      const sel = $("gw-explain-route").value;
      if (!sel) throw new Error("No gateway route available");
      const parts = sel.split("|");
      const body = {
        route: parts[0],
        classification: parts[1],
        prompt: $("gw-explain-prompt").value.trim() || "Explain route selection",
        routing_mode: $("gw-explain-mode").value,
      };
      if ($("gw-explain-max-cost").value.trim() !== "") {
        body.max_cost_nanos = Number($("gw-explain-max-cost").value.trim());
      }
      const res = await api("POST", "/api/v1/models/explain", body);
      $("gw-explain-summary").textContent = res.summary;
      const box = $("gw-explain-result");
      box.textContent = "";
      res.decisions.forEach((d) => {
        const row = document.createElement("div");
        row.className = "row-item";
        const meta = document.createElement("div");
        meta.className = "row-meta";
        const t = document.createElement("span");
        t.className = "row-title";
        t.textContent = d.provider + " (" + d.model + ")";
        const s = document.createElement("span");
        s.className = "row-sub";
        s.textContent = [
          "reason=" + d.reason,
          "tier=" + d.tier,
          d.estimated_cost_nanos !== null ? "est_nanos=" + d.estimated_cost_nanos : "unpriced",
        ].join(" · ");
        meta.append(t, s);
        row.append(meta, statusPill(d.status));
        box.appendChild(row);
      });
    } catch (err) { toast(err.message, "err"); }
  });

  $("gw-estimate-btn").addEventListener("click", async () => {
    try {
      const prompt = $("gw-est-prompt").value.trim();
      if (!prompt) throw new Error("Enter a prompt to estimate");
      const sel = $("gw-explain-route").value;
      const body = {
        prompt,
        max_output_tokens: Number($("gw-est-max-out").value) || 256,
      };
      if (sel) body.route = sel.split("|")[0];
      const res = await api("POST", "/api/v1/models/estimate", body);
      $("gw-estimate-out").textContent = JSON.stringify(res, null, 2);
    } catch (err) { toast(err.message, "err"); }
  });

  $("discover-models-btn").addEventListener("click", async () => {
    try {
      const items = await api("POST", "/api/v1/models/discover");
      const box = $("gw-discover-list");
      box.textContent = "";
      if (!items.length) {
        box.textContent = "No providers configured.";
        return;
      }
      items.forEach((item) => {
        const row = document.createElement("div");
        row.className = "row-item";
        const meta = document.createElement("div");
        meta.className = "row-meta";
        const t = document.createElement("span");
        t.className = "row-title";
        t.textContent = item.provider + " (" + item.family + ")";
        const s = document.createElement("span");
        s.className = "row-sub";
        s.textContent = item.local
          ? "model=" + item.configured_model + " · found=" + (item.discovered_models.length ? item.discovered_models.join(", ") : "none")
          : "Remote public provider skipped during loopback discovery";
        meta.append(t, s);
        row.append(meta, statusPill(item.status));
        box.appendChild(row);
      });
      toast("Loopback discovery completed (" + items.length + " providers)", "ok");
    } catch (err) { toast(err.message, "err"); }
  });

  // Sandbox dry-run check
  $("sb-check-btn").addEventListener("click", async () => {
    try {
      const args = $("sb-args").value.trim() ? $("sb-args").value.trim().split(/\s+/) : [];
      const res = await api("POST", "/api/v1/sandbox/check", {
        command: $("sb-cmd").value.trim(),
        args,
        timeout_seconds: Number($("sb-timeout").value) || 5,
        network: $("sb-net").checked,
      });
      $("sb-check-out").textContent = JSON.stringify(res, null, 2);
    } catch (err) { toast(err.message, "err"); }
  });

  // Refresh buttons
  document.querySelectorAll('[id^="refresh-"]').forEach(btn => btn.addEventListener("click", refreshActive));
  window.addEventListener("unhandledrejection", event => {
    event.preventDefault();
    toast(event.reason?.message || "Request failed", "err");
  });

  $("replay-run-btn").disabled = $("export-otlp-btn").disabled = $("flight-recorder-btn").disabled = $("cancel-run-btn").disabled = true;
  loadTemplate("release_review");
  checkHealth();
})();
