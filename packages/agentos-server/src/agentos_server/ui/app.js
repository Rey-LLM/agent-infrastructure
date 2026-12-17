(function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  const TEMPLATE_META = [
    {
      key: "release_review",
      id: "release-review",
      name: "Release Review",
      category: "offline",
      desc: "Two parallel checklist agents merged via a fail-fast join. Runs offline at $0.",
      spec: {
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
    },
    {
      key: "approval_publish",
      id: "publish-report",
      name: "Approval-Gated Publish",
      category: "approvals",
      desc: "Parallel review pausing at a durable human gate before writing a SHA-256 report.",
      spec: {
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
    },
    {
      key: "memory_review",
      id: "memory-review",
      name: "Memory-Augmented Review",
      category: "memory",
      desc: "Retrieves actor-scoped lexical memory and flags uncaptured context on offline replay.",
      spec: {
        schema_version: 1,
        max_model_calls: 2,
        max_tool_calls: 0,
        output: "memory-check",
        nodes: [
          { kind: "fixture_agent", id: "memory-check", memory_query: "rollback", required_terms: ["migration", "rollback"] },
        ],
      },
    },
    {
      key: "conditional_branch",
      id: "conditional-review",
      name: "Conditional Branch & Transform",
      category: "branching",
      desc: "Calls read_notes and routes findings through conditional transform branches.",
      spec: {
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
    },
    {
      key: "multi_agent_triage",
      id: "incident-triage",
      name: "Multi-Agent Incident Triage",
      category: "multi-agent",
      desc: "Three specialist agents collaborate, filter missing gaps, bound fan-out, and request signoff.",
      spec: {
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
    },
    {
      key: "free_gateway_review",
      id: "free-gateway-review",
      name: "Free & Local Model Gateway Review",
      category: "gateway",
      desc: "Routes an agent step through Model Gateway with routing_mode='free_only' (requires --enable-gateway).",
      spec: {
        schema_version: 1,
        max_model_calls: 2,
        max_tool_calls: 0,
        output: "gateway-agent",
        nodes: [
          { kind: "fixture_agent", id: "gateway-agent", required_terms: ["migration", "compatibility"], model_route: "free-review", routing_mode: "free_only" },
        ],
      },
    },
  ];

  const TEMPLATES = Object.fromEntries(TEMPLATE_META.map((t) => [t.key, t.spec]));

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

  const KIND_ACCENT = {
    fixture_agent: "var(--accent)",
    approval: "var(--warn)",
    join: "var(--ok)",
    transform: "var(--text-secondary)",
    fan_out: "var(--text-secondary)",
  };

  const state = {
    token: "",
    connected: false,
    autoTimer: null,
    selectedNodeId: null,
    positions: {},
    zoom: 1,
    pan: { x: 0, y: 0 },
    dragging: null,
    panning: null,
    tools: [],
    workflows: [],
    runs: [],
    selectedRunId: null,
    selectedRunData: null,
    selectedRunNodeId: null,
    selectedSubtab: "steps",
    lastReplay: null,
    lastDiagnosis: null,
    gatewayRoutes: [],
    gatewayHealth: [],
    gatewayFilter: "all",
    agents: [],
    selectedAgentId: null,
    selectedAgentRevision: null,
    pgSessions: [],
    pgSessionId: null,
    pgDetail: null,
    pgSelectedTurnId: null,
    pgActiveTurnId: null,
    pgAbort: null,
    teams: [],
    teamRuns: [],
    teamDraftMembers: [],
    selectedTeamRunId: null,
    arenaRuns: [],
    selectedArenaId: null,
    selectedArtifact: null,
    lastSessionRev: 0,
    cmdIndex: 0,
    cmdMatches: [],
  };

  function $(id) { return document.getElementById(id); }

  function toast(message, kind) {
    const el = document.createElement("div");
    el.className = "toast" + (kind ? " " + kind : "");
    el.textContent = message;
    $("toast-stack").appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  function statusKind(status) {
    if (["succeeded", "approved", "active", "ok", "ready", "completed", "match", "healthy", "selected"].includes(status)) return "ok";
    if (["waiting_approval", "pending", "paused", "queued", "incomplete", "degraded", "fallback_eligible", "skipped_remote", "waiting"].includes(status)) return "warn";
    if (["failed", "denied", "expired", "cancelled", "rejected", "error", "different", "rate_limited", "circuit_open", "attempted_failed", "unreachable", "http_error"].includes(status)) return "err";
    if (["running", "claimed"].includes(status)) return "info";
    return "muted";
  }

  function statusIndicator(status, labelOverride) {
    const wrap = document.createElement("span");
    wrap.className = "status-inline";
    const dot = document.createElement("span");
    dot.className = "status-dot dot-" + statusKind(status);
    dot.setAttribute("aria-hidden", "true");
    const txt = document.createElement("span");
    txt.className = "status-label";
    txt.textContent = labelOverride || status;
    wrap.append(dot, txt);
    return wrap;
  }

  function setStatusInline(id, status, text) {
    const el = $(id);
    if (!el) return;
    el.replaceChildren();
    const dot = document.createElement("span");
    dot.className = "status-dot dot-" + statusKind(status);
    dot.setAttribute("aria-hidden", "true");
    const lbl = document.createElement("span");
    lbl.className = "status-label";
    lbl.textContent = text;
    el.append(dot, lbl);
  }

  function tagInline(text, variant) {
    const el = document.createElement("span");
    el.className = "tag-inline" + (variant ? " tag-" + variant : "");
    el.textContent = text;
    return el;
  }

  function confirmAction(title, message, confirmLabel) {
    return new Promise((resolve) => {
      const dlg = $("confirm-dialog");
      $("confirm-title").textContent = title;
      $("confirm-message").textContent = message;
      $("confirm-ok-btn").textContent = confirmLabel || "Confirm";
      const cleanup = (accepted) => {
        $("confirm-ok-btn").removeEventListener("click", onOk);
        $("confirm-cancel-btn").removeEventListener("click", onCancel);
        dlg.removeEventListener("cancel", onCancel);
        if (dlg.open) dlg.close();
        resolve(accepted);
      };
      const onOk = () => cleanup(true);
      const onCancel = (ev) => {
        if (ev) ev.preventDefault();
        cleanup(false);
      };
      $("confirm-ok-btn").addEventListener("click", onOk);
      $("confirm-cancel-btn").addEventListener("click", onCancel);
      dlg.addEventListener("cancel", onCancel);
      dlg.showModal();
      $("confirm-ok-btn").focus();
    });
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
    const data = text ? JSON.parse(text, (key, value, ctx) => {
      if ((key === "model_charged_nanos" || key === "charged_nanos" || key === "remaining_nanos") &&
          typeof value === "number" && !Number.isSafeInteger(value)) {
        // Use the original integer when available. Never display a rounded charge.
        return /^\d+$/.test(ctx?.source) ? ctx.source : null;
      }
      return value;
    }) : null;
    if (!resp.ok) {
      const msg = data && data.title ? data.code + ": " + data.title : "HTTP " + resp.status;
      throw new Error(msg);
    }
    return data;
  }

  function randomKey(prefix) {
    return (prefix || "ui") + "-" + Math.random().toString(16).slice(2) + Date.now().toString(16);
  }

  function renderThemeIcon(theme) {
    const btn = $("theme-toggle");
    if (!btn) return;
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("aria-hidden", "true");
    if (theme === "light") {
      btn.title = "Switch to Dark theme";
      btn.setAttribute("aria-label", "Switch to Dark theme");
      const moon = document.createElementNS(SVG_NS, "path");
      moon.setAttribute("d", "M12.8 10.2A5.5 5.5 0 0 1 5.8 3.2a5.5 5.5 0 1 0 7 7z");
      svg.appendChild(moon);
    } else {
      btn.title = "Switch to Light theme";
      btn.setAttribute("aria-label", "Switch to Light theme");
      const c = document.createElementNS(SVG_NS, "circle");
      c.setAttribute("cx", "8");
      c.setAttribute("cy", "8");
      c.setAttribute("r", "3");
      const rays = document.createElementNS(SVG_NS, "path");
      rays.setAttribute("d", "M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M12.6 3.4l-1.1 1.1M4.5 11.5l-1.1 1.1");
      svg.append(c, rays);
    }
    btn.replaceChildren(svg);
  }

  function applyTheme(theme) {
    const next = theme === "light" ? "light" : "dark";
    const root = document.documentElement;
    root.classList.add("no-theme-transition");
    root.setAttribute("data-theme", next);
    void root.offsetHeight;
    root.classList.remove("no-theme-transition");
    renderThemeIcon(next);
    try { localStorage.setItem("agentos_theme", next); } catch (_) {}
  }

  function formatUsd(raw) {
    const match = /^(\d+)(?:\.(\d{1,9}))?$/.exec(String(raw));
    if (!match) return "unpriced";
    const fraction = (match[2] || "").replace(/0+$/, "").padEnd(2, "0");
    return "$" + match[1] + "." + fraction;
  }

  function formatNanos(raw) {
    if (!/^\d+$/.test(String(raw))) return "unpriced";
    const digits = String(raw).padStart(10, "0");
    return formatUsd(digits.slice(0, -9) + "." + digits.slice(-9));
  }

  function toggleTheme() {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(cur === "dark" ? "light" : "dark");
  }

  function toggleSidebar() {
    const shell = $("app-shell");
    const collapsed = shell.classList.toggle("collapsed");
    $("sidebar-toggle").setAttribute("aria-expanded", String(!collapsed));
    try { localStorage.setItem("agentos_sidebar", collapsed ? "collapsed" : "open"); } catch (_) {}
  }

  async function checkHealth() {
    try {
      const resp = await fetch("/health/ready", { credentials: "omit" });
      if (resp.ok) setStatusInline("health-pill", "ok", "API Ready");
      else setStatusInline("health-pill", "err", "Unready");
    } catch (_) {
      setStatusInline("health-pill", "err", "Offline");
    }
  }

  function workflowId() {
    const id = $("wf-id").value.trim();
    if (!/^[a-z0-9_-]{1,64}$/.test(id)) {
      throw new Error("Use 1–64 lowercase letters, digits, underscores or hyphens for workflow_id.");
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

  function lintSpecNodes(spec) {
    const errors = Object.create(null);
    const seen = new Set();
    const ids = new Set(spec.nodes.map((n) => n.id));
    spec.nodes.forEach((n) => {
      const errs = [];
      if (!/^[a-z0-9_-]{1,64}$/.test(n.id)) errs.push("Invalid ID");
      if (seen.has(n.id)) errs.push("Duplicate ID");
      seen.add(n.id);
      if (n.depends_on && n.depends_on.some((d) => !ids.has(d) || d === n.id)) errs.push("Bad dependency");
      if (n.kind === "fixture_agent" && (!Array.isArray(n.required_terms) || !n.required_terms.length)) errs.push("Needs terms");
      if (n.kind === "fixture_agent" && n.routing_mode && !n.model_route) errs.push("Route required");
      if (n.kind === "join" && (!Array.isArray(n.depends_on) || n.depends_on.length < 2)) errs.push("Join needs >=2 deps");
      if (errs.length) errors[n.id] = errs.join("; ");
    });
    return errors;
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
        nextPos[n.id] = { x: 36 + Number(c) * 218, y: 36 + (idx + (rows - cols[c].length) / 2) * 102 };
      });
    });
    return nextPos;
  }

  function addArrowMarker(svg, id, color) {
    const defs = document.createElementNS(SVG_NS, "defs");
    const marker = document.createElementNS(SVG_NS, "marker");
    marker.setAttribute("id", id);
    marker.setAttribute("viewBox", "0 0 10 10");
    marker.setAttribute("refX", "8.5");
    marker.setAttribute("refY", "5");
    marker.setAttribute("markerWidth", "6");
    marker.setAttribute("markerHeight", "6");
    marker.setAttribute("orient", "auto-start-reverse");
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", "M 1 1.5 L 9 5 L 1 8.5 z");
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
      $("json-errors").textContent = $("wf-feedback").textContent;
      document.querySelectorAll(".studio-toolrail [id^=add-], #auto-layout-btn").forEach((b) => { b.disabled = true; });
      $("delete-node-btn").classList.add("hidden");
      return;
    }

    document.querySelectorAll(".studio-toolrail [id^=add-], #auto-layout-btn").forEach((b) => { b.disabled = false; });
    const nodes = spec.nodes;
    const nodeErrors = lintSpecNodes(spec);
    const errCount = Object.keys(nodeErrors).length;
    $("json-errors").textContent = errCount ? errCount + " node issue(s)" : "Schema ok";

    const autoPos = computeAutoLayout(spec);
    nodes.forEach((n) => {
      if (!state.positions[n.id]) state.positions[n.id] = autoPos[n.id];
    });

    const maxX = Math.max(620, ...nodes.map((n) => state.positions[n.id].x + 220));
    const maxY = Math.max(300, ...nodes.map((n) => state.positions[n.id].y + 110));
    const vbW = Math.round(maxX / state.zoom);
    const vbH = Math.round(maxY / state.zoom);
    svg.setAttribute("viewBox", [state.pan.x, state.pan.y, vbW, vbH].join(" "));
    $("canvas-coords").textContent = Math.round(state.zoom * 100) + "%";
    addArrowMarker(svg, "dag-arrow", "var(--node-edge)");

    nodes.forEach((n) => {
      (n.depends_on || []).forEach((p) => {
        const a = state.positions[p];
        const b = state.positions[n.id];
        if (!a || !b) return;
        const x1 = a.x + 178;
        const y1 = a.y + 32;
        const x2 = b.x;
        const y2 = b.y + 32;
        const cx = (x1 + x2) / 2;
        const path = document.createElementNS(SVG_NS, "path");
        path.setAttribute("d", "M " + x1 + " " + y1 + " C " + cx + " " + y1 + ", " + cx + " " + y2 + ", " + x2 + " " + y2);
        path.setAttribute("fill", "none");
        path.setAttribute("stroke", "var(--node-edge)");
        path.setAttribute("stroke-width", "1.6");
        path.setAttribute("marker-end", "url(#dag-arrow)");
        svg.appendChild(path);
        if (n.when && n.when !== "always") {
          const lbl = document.createElementNS(SVG_NS, "text");
          lbl.setAttribute("x", String(cx));
          lbl.setAttribute("y", String((y1 + y2) / 2 - 6));
          lbl.setAttribute("text-anchor", "middle");
          lbl.setAttribute("fill", "var(--warn)");
          lbl.setAttribute("font-size", "10");
          lbl.setAttribute("font-family", "var(--font-mono)");
          lbl.textContent = n.when;
          svg.appendChild(lbl);
        }
      });
    });

    nodes.forEach((n) => {
      const pos = state.positions[n.id];
      const g = document.createElementNS(SVG_NS, "g");
      g.setAttribute("data-node-id", n.id);

      const isSelected = state.selectedNodeId === n.id;
      const isOutput = spec.output === n.id;
      const hasErr = Boolean(nodeErrors[n.id]);
      const accent = hasErr ? "var(--err)" : (KIND_ACCENT[n.kind] || "var(--text-muted)");
      const stroke = hasErr ? "var(--err)" : (isSelected ? "var(--accent)" : "var(--border-strong)");

      const rect = document.createElementNS(SVG_NS, "rect");
      rect.setAttribute("class", "node-frame");
      rect.setAttribute("x", String(pos.x));
      rect.setAttribute("y", String(pos.y));
      rect.setAttribute("width", "178");
      rect.setAttribute("height", "64");
      rect.setAttribute("rx", "4");
      rect.setAttribute("fill", isSelected ? "var(--node-selected-bg)" : "var(--node-bg)");
      rect.setAttribute("stroke", stroke);
      rect.setAttribute("stroke-width", isSelected || hasErr ? "1.8" : "1");
      g.appendChild(rect);

      // Left kind stripe
      const stripe = document.createElementNS(SVG_NS, "rect");
      stripe.setAttribute("x", String(pos.x));
      stripe.setAttribute("y", String(pos.y));
      stripe.setAttribute("width", "3");
      stripe.setAttribute("height", "64");
      stripe.setAttribute("rx", "1");
      stripe.setAttribute("fill", accent);
      g.appendChild(stripe);

      // Input/output port indicators
      const portOut = document.createElementNS(SVG_NS, "circle");
      portOut.setAttribute("cx", String(pos.x + 178));
      portOut.setAttribute("cy", String(pos.y + 32));
      portOut.setAttribute("r", "3");
      portOut.setAttribute("fill", isOutput ? "var(--ok)" : "var(--border-strong)");
      g.appendChild(portOut);
      if (n.depends_on && n.depends_on.length) {
        const portIn = document.createElementNS(SVG_NS, "circle");
        portIn.setAttribute("cx", String(pos.x));
        portIn.setAttribute("cy", String(pos.y + 32));
        portIn.setAttribute("r", "3");
        portIn.setAttribute("fill", "var(--border-strong)");
        g.appendChild(portIn);
      }

      const title = document.createElementNS(SVG_NS, "text");
      title.setAttribute("x", String(pos.x + 11));
      title.setAttribute("y", String(pos.y + 22));
      title.setAttribute("fill", "var(--text)");
      title.setAttribute("font-size", "11.5");
      title.setAttribute("font-weight", "600");
      title.setAttribute("font-family", "var(--font-mono)");
      title.textContent = n.id.length > 20 ? n.id.slice(0, 19) + "…" : n.id;
      g.appendChild(title);

      const sub = document.createElementNS(SVG_NS, "text");
      sub.setAttribute("x", String(pos.x + 11));
      sub.setAttribute("y", String(pos.y + 39));
      sub.setAttribute("fill", "var(--text-secondary)");
      sub.setAttribute("font-size", "10.5");
      sub.textContent = n.kind === "approval" ? "approval · " + (n.mode || "closed") : n.kind;
      g.appendChild(sub);

      const tags = [];
      if (hasErr) tags.push("ERR");
      if (n.model_route) tags.push("gw:" + n.model_route);
      if (n.tools && n.tools.length) tags.push("tool:" + n.tools[0]);
      if (isOutput) tags.push("OUT");
      if (tags.length) {
        const meta = document.createElementNS(SVG_NS, "text");
        meta.setAttribute("x", String(pos.x + 11));
        meta.setAttribute("y", String(pos.y + 54));
        meta.setAttribute("fill", hasErr ? "var(--err)" : (isOutput ? "var(--ok)" : "var(--accent)"));
        meta.setAttribute("font-size", "9.5");
        meta.setAttribute("font-family", "var(--font-mono)");
        meta.textContent = tags.join(" · ").slice(0, 26);
        g.appendChild(meta);
      }

      g.setAttribute("tabindex", "0");
      g.setAttribute("role", "button");
      g.setAttribute("aria-label", "Edit " + n.id);
      g.setAttribute("aria-pressed", String(isSelected));
      g.addEventListener("keydown", (ev) => {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        ev.preventDefault();
        state.selectedNodeId = n.id;
        openInspectorTab("node");
        renderDag();
        renderNodeInspector();
        const focused = svg.querySelector('[aria-pressed="true"]');
        if (focused) focused.focus();
      });
      g.addEventListener("pointerdown", (ev) => {
        ev.stopPropagation();
        ev.preventDefault();
        state.selectedNodeId = n.id;
        openInspectorTab("node");
        const ctm = svg.getScreenCTM();
        state.dragging = {
          id: n.id,
          startX: ev.clientX,
          startY: ev.clientY,
          origX: pos.x,
          origY: pos.y,
          scaleX: ctm ? 1 / ctm.a : 1,
          scaleY: ctm ? 1 / ctm.d : 1,
        };
        renderDag();
        renderNodeInspector();
      });

      svg.appendChild(g);
    });

    $("wf-feedback").textContent = nodes.length + " nodes";
  }

  $("dag-canvas").addEventListener("pointerdown", (ev) => {
    if (ev.target !== $("dag-canvas")) return;
    const ctm = $("dag-canvas").getScreenCTM();
    state.panning = {
      startX: ev.clientX,
      startY: ev.clientY,
      origX: state.pan.x,
      origY: state.pan.y,
      scaleX: ctm ? 1 / ctm.a : 1,
      scaleY: ctm ? 1 / ctm.d : 1,
    };
  });

  $("dag-canvas").addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const step = ev.deltaY > 0 ? -0.1 : 0.1;
    state.zoom = Math.max(0.55, Math.min(1.8, +(state.zoom + step).toFixed(2)));
    renderDag();
  }, { passive: false });

  window.addEventListener("pointermove", (ev) => {
    if (state.dragging) {
      const d = state.dragging;
      const nx = Math.max(10, Math.round(d.origX + (ev.clientX - d.startX) * d.scaleX));
      const ny = Math.max(10, Math.round(d.origY + (ev.clientY - d.startY) * d.scaleY));
      state.positions[d.id] = { x: nx, y: ny };
      renderDag();
    } else if (state.panning) {
      const p = state.panning;
      state.pan.x = Math.round(p.origX - (ev.clientX - p.startX) * p.scaleX);
      state.pan.y = Math.round(p.origY - (ev.clientY - p.startY) * p.scaleY);
      renderDag();
    }
  });

  for (const event of ["pointerup", "pointercancel", "blur"]) {
    window.addEventListener(event, () => {
      state.dragging = null;
      state.panning = null;
    });
  }

  function openInspectorTab(name) {
    document.querySelectorAll(".itab").forEach((b) => {
      const active = b.dataset.itab === name;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll(".itab-pane").forEach((p) => p.classList.toggle("active", p.id === "itab-" + name));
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
      p.className = "muted small";
      p.textContent = "Select a node on the canvas to edit its properties.";
      container.appendChild(p);
      return;
    }
    delBtn.classList.remove("hidden");
    const nodeErr = lintSpecNodes(spec)[node.id];
    if (nodeErr) {
      const warn = document.createElement("div");
      warn.className = "notice-strip";
      warn.textContent = "Validation issue: " + nodeErr;
      container.appendChild(warn);
    }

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
      grp.append(lbl, inputEl);
      container.appendChild(grp);
    }

    const idIn = document.createElement("input");
    idIn.type = "text";
    idIn.className = "mono";
    idIn.value = node.id;
    idIn.addEventListener("change", () => {
      const nextId = idIn.value.trim();
      if (nextId === node.id) return;
      if (!nextId || nodes.some((n) => n.id === nextId)) {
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
    outWrap.className = "check-inline";
    const outCheck = document.createElement("input");
    outCheck.type = "radio";
    outCheck.name = "workflow-output";
    outCheck.checked = spec.output === node.id;
    outCheck.addEventListener("change", () => {
      spec.output = node.id;
      writeEditorSpec(spec);
    });
    outWrap.append(outCheck, document.createTextNode("Workflow output node"));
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

    const depBox = document.createElement("div");
    depBox.className = "dep-list";
    nodes.filter((o) => o.id !== node.id).forEach((other) => {
      const lbl = document.createElement("label");
      lbl.className = "check-inline";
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
      lbl.append(cb, document.createTextNode(other.id));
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
      toolIn.className = "mono";
      toolIn.placeholder = "e.g. read_notes, publish_report";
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
      routeIn.className = "mono";
      routeIn.placeholder = "e.g. free-review";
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
      actIn.className = "mono";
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
      maxIn.className = "mono";
      maxIn.min = "1";
      maxIn.max = "64";
      maxIn.value = String(node.max_items || 16);
      maxIn.addEventListener("change", () => { node.max_items = Number(maxIn.value) || 16; writeEditorSpec(spec); });
      addField("Max Items", maxIn);
    }
  }

  function renderStudioTemplatesList() {
    const box = $("studio-templates-list");
    box.textContent = "";
    TEMPLATE_META.forEach((tpl) => {
      const row = document.createElement("div");
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const t = document.createElement("span");
      t.className = "ledger-title";
      t.textContent = tpl.name;
      const s = document.createElement("span");
      s.className = "ledger-sub";
      s.textContent = tpl.desc;
      meta.append(t, s);
      const btn = document.createElement("button");
      btn.className = "btn btn-xs";
      btn.type = "button";
      btn.textContent = "Load";
      btn.addEventListener("click", () => {
        $("wf-template").value = tpl.key;
        $("wf-id").value = tpl.id;
        loadTemplate(tpl.key);
        openInspectorTab("node");
        toast("Loaded template: " + tpl.name, "ok");
      });
      row.append(meta, btn);
      box.appendChild(row);
    });
  }

  function renderRunMiniDag(spec, steps) {
    const svg = $("run-dag-canvas");
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    if (!spec || !Array.isArray(spec.nodes)) return;
    const stepById = Object.create(null);
    (steps || []).forEach((s) => { stepById[s.node_id] = s; });
    const pos = computeAutoLayout(spec);
    const minX = Math.min(...Object.values(pos).map((p) => p.x));
    const minY = Math.min(...Object.values(pos).map((p) => p.y));
    const coords = Object.create(null);
    Object.entries(pos).forEach(([id, p]) => {
      coords[id] = { x: Math.round((p.x - minX) * 0.84) + 12, y: Math.round((p.y - minY) * 0.56) + 14 };
    });
    const width = Math.max(540, ...Object.values(coords).map((p) => p.x + 162));
    const height = Math.max(126, ...Object.values(coords).map((p) => p.y + 62));
    svg.setAttribute("viewBox", [0, 0, width, height].join(" "));
    svg.setAttribute("preserveAspectRatio", "xMinYMid meet");
    addArrowMarker(svg, "mini-arrow", "var(--node-edge)");

    spec.nodes.forEach((n) => {
      (n.depends_on || []).forEach((p) => {
        if (!coords[p] || !coords[n.id]) return;
        const x1 = coords[p].x + 142;
        const y1 = coords[p].y + 23;
        const x2 = coords[n.id].x;
        const y2 = coords[n.id].y + 23;
        const cx = (x1 + x2) / 2;
        const path = document.createElementNS(SVG_NS, "path");
        path.setAttribute("d", "M " + x1 + " " + y1 + " C " + cx + " " + y1 + ", " + cx + " " + y2 + ", " + x2 + " " + y2);
        path.setAttribute("fill", "none");
        path.setAttribute("stroke", "var(--node-edge)");
        path.setAttribute("stroke-width", "1.4");
        path.setAttribute("marker-end", "url(#mini-arrow)");
        svg.appendChild(path);
      });
    });

    const colorMap = {
      succeeded: "var(--ok)",
      failed: "var(--err)",
      waiting_approval: "var(--warn)",
      claimed: "var(--accent)",
      skipped: "var(--text-muted)",
    };

    spec.nodes.forEach((n) => {
      const step = stepById[n.id];
      const st = step ? step.status : "pending";
      const stripeColor = colorMap[st] || "var(--border-strong)";
      const isFocused = state.selectedRunNodeId === n.id;
      const x = coords[n.id].x;
      const y = coords[n.id].y;

      const g = document.createElementNS(SVG_NS, "g");
      g.setAttribute("role", "button");
      g.setAttribute("tabindex", "0");
      g.setAttribute("aria-label", "Inspect step " + n.id + " (" + st + ")");
      g.setAttribute("aria-pressed", String(isFocused));

      const rect = document.createElementNS(SVG_NS, "rect");
      rect.setAttribute("x", String(x));
      rect.setAttribute("y", String(y));
      rect.setAttribute("width", "142");
      rect.setAttribute("height", "46");
      rect.setAttribute("rx", "4");
      rect.setAttribute("fill", isFocused ? "var(--node-selected-bg)" : "var(--node-bg)");
      rect.setAttribute("stroke", isFocused ? "var(--accent)" : "var(--border-strong)");
      rect.setAttribute("stroke-width", isFocused ? "2" : "1");
      g.appendChild(rect);

      const stripe = document.createElementNS(SVG_NS, "rect");
      stripe.setAttribute("x", String(x));
      stripe.setAttribute("y", String(y));
      stripe.setAttribute("width", "3");
      stripe.setAttribute("height", "46");
      stripe.setAttribute("fill", stripeColor);
      g.appendChild(stripe);

      const t1 = document.createElementNS(SVG_NS, "text");
      t1.setAttribute("x", String(x + 10));
      t1.setAttribute("y", String(y + 19));
      t1.setAttribute("fill", "var(--text)");
      t1.setAttribute("font-size", "10");
      t1.setAttribute("font-weight", "600");
      t1.setAttribute("font-family", "var(--font-mono)");
      t1.textContent = n.id.length > 20 ? n.id.slice(0, 19) + "…" : n.id;
      g.appendChild(t1);

      const t2 = document.createElementNS(SVG_NS, "text");
      t2.setAttribute("x", String(x + 10));
      t2.setAttribute("y", String(y + 34));
      t2.setAttribute("fill", stripeColor);
      t2.setAttribute("font-size", "9.5");
      t2.textContent = st;
      g.appendChild(t2);

      const selectStep = () => {
        state.selectedRunNodeId = state.selectedRunNodeId === n.id ? null : n.id;
        renderRunMiniDag(spec, steps);
        renderSelectedStepBanner();
        renderRunSubpanel();
      };
      g.addEventListener("click", selectStep);
      g.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          selectStep();
        }
      });
      svg.appendChild(g);
    });
  }

  function renderSelectedStepBanner() {
    const bar = $("selected-step-banner");
    const d = state.selectedRunData;
    if (!d || !state.selectedRunNodeId) {
      bar.classList.add("hidden");
      bar.textContent = "";
      return;
    }
    const step = d.steps.find((s) => s.node_id === state.selectedRunNodeId);
    bar.classList.remove("hidden");
    bar.replaceChildren();
    const info = document.createElement("div");
    info.className = "toolbar";
    const idEl = document.createElement("strong");
    idEl.className = "mono";
    idEl.textContent = state.selectedRunNodeId;
    info.append(idEl, statusIndicator(step ? step.status : "pending"));
    if (step && step.error_code) info.appendChild(tagInline(step.error_code, "err"));
    if (step && step.result && step.result.findings && step.result.findings.length) {
      const fTxt = document.createElement("span");
      fTxt.className = "mono small muted";
      fTxt.textContent = step.result.findings.map((f) => f.term + ":" + (f.present ? "yes" : "no")).join(" · ");
      info.appendChild(fTxt);
    }
    const clearBtn = document.createElement("button");
    clearBtn.className = "btn btn-xs";
    clearBtn.type = "button";
    clearBtn.textContent = "Clear node filter";
    clearBtn.addEventListener("click", () => {
      state.selectedRunNodeId = null;
      renderRunMiniDag(d.spec, d.steps);
      renderSelectedStepBanner();
      renderRunSubpanel();
    });
    bar.append(info, clearBtn);
  }

  function renderRunSubpanel() {
    const box = $("run-subpanel");
    box.textContent = "";
    const d = state.selectedRunData;
    if (!d) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "Select a run to inspect attempts, diagnosis, trace waterfall, checkpoints, and offline replay.";
      box.appendChild(empty);
      return;
    }
    const tab = state.selectedSubtab;
    const focusNode = state.selectedRunNodeId;

    if (tab === "steps") {
      const attempts = d.steps.flatMap((step) => step.attempts.length
        ? step.attempts.map((attempt, index) => ({ step, attempt, index }))
        : [{ step }]);
      attempts.sort((a, b) => (a.attempt?.started_at ?? Infinity) - (b.attempt?.started_at ?? Infinity));

      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      const tbl = document.createElement("table");
      tbl.className = "data-table";
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      ["Node", "Status", "Started (UTC)", "Duration", "Fence", "Calls / Tools", "Error"].forEach((h) => {
        const th = document.createElement("th");
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      attempts.forEach(({ step, attempt, index }) => {
        const tr = document.createElement("tr");
        tr.className = "attempt" + (focusNode === step.node_id ? " row-highlighted" : "");
        const tdNode = document.createElement("td");
        tdNode.className = "mono";
        tdNode.textContent = step.node_id + (index ? " #" + (index + 1) : "");
        const tdStatus = document.createElement("td");
        tdStatus.appendChild(statusIndicator(attempt?.status ?? step.status));
        const tdStart = document.createElement("td");
        tdStart.className = "mono muted";
        tdStart.textContent = attempt ? new Date(attempt.started_at).toISOString().slice(11, 23) : "—";
        const tdDur = document.createElement("td");
        tdDur.className = "mono";
        tdDur.textContent = attempt ? (attempt.finished_at == null ? "running" : (attempt.finished_at - attempt.started_at) + " ms") : "—";
        const tdFence = document.createElement("td");
        tdFence.className = "mono muted";
        tdFence.textContent = attempt ? "fence " + attempt.fence : "—";
        const tdCalls = document.createElement("td");
        tdCalls.className = "mono muted";
        tdCalls.textContent = attempt ? (attempt.model_calls + "m / " + attempt.tool_calls + "t") : "—";
        const tdErr = document.createElement("td");
        tdErr.className = "mono";
        const errCode = attempt ? attempt.error_code : step.error_code;
        if (errCode) tdErr.appendChild(tagInline(errCode, "err"));
        else tdErr.textContent = "—";
        tr.append(tdNode, tdStatus, tdStart, tdDur, tdFence, tdCalls, tdErr);
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      wrap.appendChild(tbl);
      box.appendChild(wrap);
    } else if (tab === "diagnosis") {
      const diag = state.lastDiagnosis && state.lastDiagnosis.run_id === state.selectedRunId ? state.lastDiagnosis : null;
      if (!diag) {
        const msg = document.createElement("div");
        msg.className = "empty-inline";
        msg.textContent = "Loading run diagnosis…";
        box.appendChild(msg);
        api("GET", "/api/v1/runs/" + state.selectedRunId + "/diagnosis").then((res) => {
          if (!msg.isConnected || state.selectedRunId !== res.run_id || state.selectedSubtab !== "diagnosis") return;
          state.lastDiagnosis = res;
          renderRunSubpanel();
        }).catch((err) => {
          if (msg.isConnected) msg.textContent = "Diagnosis unavailable: " + err.message;
        });
        return;
      }
      const banner = document.createElement("div");
      banner.className = "diag-banner";
      const head = document.createElement("div");
      head.className = "toolbar";
      head.append(statusIndicator(diag.outcome), tagInline(diag.root_cause_category, diag.outcome === "failed" ? "err" : ""));
      if (diag.recommended_fork_checkpoint_id) {
        const forkBtn = document.createElement("button");
        forkBtn.className = "btn btn-primary btn-xs";
        forkBtn.type = "button";
        forkBtn.textContent = "Fork Safe Checkpoint";
        forkBtn.addEventListener("click", async () => {
          const ok = await confirmAction(
            "Fork from safe checkpoint?",
            "Starts a new live run from checkpoint " + diag.recommended_fork_checkpoint_id.slice(0, 12) + ". Remaining steps may run tools and request fresh approvals.",
            "Fork Run"
          );
          if (!ok) return;
          try {
            const forked = await api("POST", "/api/v1/checkpoints/" + diag.recommended_fork_checkpoint_id + "/fork", undefined, { "Idempotency-Key": randomKey("fork") });
            toast("Forked run " + forked.id.slice(0, 8), "ok");
            await showRun(forked.id);
          } catch (err) { toast(err.message, "err"); }
        });
        head.appendChild(forkBtn);
      }
      const sum = document.createElement("p");
      sum.textContent = diag.summary;
      const metrics = document.createElement("div");
      metrics.className = "inline-metrics";
      [
        ["Duration", diag.total_duration_ms + " ms"],
        ["Attempts", String(diag.total_attempts)],
        ["Retries", String(diag.retried_steps)],
        ["Model calls", String(diag.total_model_calls)],
        ["Tool calls", String(diag.total_tool_calls)],
      ].forEach(([k, v]) => {
        const kv = document.createElement("div");
        kv.className = "metric-kv";
        const kEl = document.createElement("span");
        kEl.className = "metric-k";
        kEl.textContent = k;
        const vEl = document.createElement("span");
        vEl.className = "metric-v";
        vEl.textContent = v;
        kv.append(kEl, vEl);
        metrics.appendChild(kv);
      });
      const ul = document.createElement("ul");
      ul.className = "diag-list";
      diag.remediations.forEach((stepTxt) => {
        const li = document.createElement("li");
        li.textContent = stepTxt;
        ul.appendChild(li);
      });
      banner.append(head, sum, metrics, ul);
      box.appendChild(banner);

      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      const tbl = document.createElement("table");
      tbl.className = "data-table";
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      ["Node", "Kind", "Status", "Attempts", "Duration", "Error"].forEach((h) => {
        const th = document.createElement("th");
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      diag.node_timeline.forEach((nd) => {
        const tr = document.createElement("tr");
        if (focusNode === nd.node_id) tr.className = "row-highlighted";
        const td1 = document.createElement("td");
        td1.className = "mono";
        td1.textContent = nd.node_id;
        const td2 = document.createElement("td");
        td2.className = "muted";
        td2.textContent = nd.kind;
        const td3 = document.createElement("td");
        td3.appendChild(statusIndicator(nd.status));
        const td4 = document.createElement("td");
        td4.className = "mono";
        td4.textContent = String(nd.attempts);
        const td5 = document.createElement("td");
        td5.className = "mono";
        td5.textContent = nd.duration_ms + " ms";
        const td6 = document.createElement("td");
        td6.className = "mono";
        if (nd.error_code) td6.appendChild(tagInline(nd.error_code, "err"));
        else td6.textContent = "—";
        tr.append(td1, td2, td3, td4, td5, td6);
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      wrap.appendChild(tbl);
      box.appendChild(wrap);
    } else if (tab === "waterfall") {
      const spans = d.traces || [];
      if (!spans.length) {
        const empty = document.createElement("div");
        empty.className = "empty-inline";
        empty.textContent = "No trace spans recorded for this run.";
        box.appendChild(empty);
        return;
      }
      const wrap = document.createElement("div");
      wrap.className = "waterfall-wrap";
      const minT = Math.min.apply(null, spans.map((s) => s.started_at));
      const maxT = Math.max.apply(null, spans.map((s) => s.ended_at));
      const total = Math.max(1, maxT - minT);
      spans.forEach((sp) => {
        const row = document.createElement("div");
        row.className = "waterfall-row" + (focusNode && sp.node_id === focusNode ? " row-highlighted" : "");
        const lbl = document.createElement("span");
        lbl.className = "waterfall-label mono";
        const spanLabel = sp.name.startsWith(sp.kind + ":") ? sp.name : "[" + sp.kind + "] " + sp.name;
        lbl.title = spanLabel;
        lbl.textContent = spanLabel;
        const track = document.createElementNS(SVG_NS, "svg");
        track.setAttribute("viewBox", "0 0 100 12");
        track.setAttribute("preserveAspectRatio", "none");
        track.setAttribute("class", "waterfall-track");
        const bar = document.createElementNS(SVG_NS, "rect");
        const leftPct = Math.min(98, Math.round(((sp.started_at - minT) / total) * 100));
        const widthPct = Math.max(2, Math.round((Math.max(1, sp.duration_ms) / total) * 100));
        bar.setAttribute("x", String(leftPct));
        bar.setAttribute("y", "2");
        bar.setAttribute("width", String(Math.min(100 - leftPct, widthPct)));
        bar.setAttribute("height", "8");
        bar.setAttribute("fill", sp.status === "error" ? "var(--err)" : "var(--accent)");
        track.appendChild(bar);
        const dur = document.createElement("span");
        dur.className = "mono muted col-right";
        dur.textContent = sp.duration_ms + " ms";
        row.append(lbl, track, dur);
        wrap.appendChild(row);
      });
      box.appendChild(wrap);
    } else if (tab === "checkpoints") {
      if (!d.checkpoints.length) {
        const empty = document.createElement("div");
        empty.className = "empty-inline";
        empty.textContent = "No checkpoints captured yet.";
        box.appendChild(empty);
        return;
      }
      const list = document.createElement("div");
      list.className = "ledger-list";
      d.checkpoints.forEach((cp) => {
        const row = document.createElement("div");
        row.className = "ledger-row";
        const meta = document.createElement("div");
        meta.className = "ledger-meta";
        const t = document.createElement("span");
        t.className = "ledger-title mono";
        t.textContent = "After " + cp.node_id + " (" + cp.status + ")";
        const s = document.createElement("span");
        s.className = "ledger-sub mono";
        s.textContent = "cp=" + cp.id.slice(0, 12) + " · " + JSON.stringify(cp.step_states);
        meta.append(t, s);
        const btn = document.createElement("button");
        btn.className = "btn btn-xs";
        btn.type = "button";
        btn.textContent = "Fork Run";
        btn.addEventListener("click", async () => {
          const ok = await confirmAction(
            "Fork live run from checkpoint?",
            "Starts a live run from checkpoint " + cp.id.slice(0, 12) + ". Remaining steps may execute tools and request fresh approvals.",
            "Fork Run"
          );
          if (!ok) return;
          try {
            const forked = await api("POST", "/api/v1/checkpoints/" + cp.id + "/fork", undefined, { "Idempotency-Key": randomKey("fork") });
            toast("Forked new run " + forked.id.slice(0, 8), "ok");
            await showRun(forked.id);
          } catch (err) { toast(err.message, "err"); }
        });
        row.append(meta, btn);
        list.appendChild(row);
      });
      box.appendChild(list);
    } else if (tab === "replay") {
      if (!state.lastReplay || state.lastReplay.run_id !== state.selectedRunId) {
        const empty = document.createElement("div");
        empty.className = "empty-inline";
        empty.textContent = "Click 'Offline Replay' above to run a zero-side-effect deterministic replay.";
        box.appendChild(empty);
        return;
      }
      const rep = state.lastReplay;
      const head = document.createElement("div");
      head.className = "diag-banner";
      const row = document.createElement("div");
      row.className = "toolbar";
      row.appendChild(statusIndicator(rep.comparison));
      const info = document.createElement("span");
      info.className = "mono small muted";
      info.textContent = "steps_replayed=" + rep.steps_replayed + " · side_effects_suppressed=" + rep.side_effects_suppressed;
      row.appendChild(info);
      head.appendChild(row);
      box.appendChild(head);

      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      const tbl = document.createElement("table");
      tbl.className = "data-table diff-table";
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      ["Node", "Recorded", "Replayed", "Comparison"].forEach((h) => {
        const th = document.createElement("th");
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      rep.diffs.forEach((df) => {
        const tr = document.createElement("tr");
        [df.node_id, df.recorded_status || "—", df.replayed_status || "—", df.reason || (df.matched ? "MATCH" : "DIFF")].forEach((val, idx) => {
          const td = document.createElement("td");
          if (idx === 0 || idx === 3) td.className = "mono";
          td.textContent = val;
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      wrap.appendChild(tbl);
      box.appendChild(wrap);
    } else if (tab === "events") {
      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      const tbl = document.createElement("table");
      tbl.className = "data-table";
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      ["Seq", "Event", "Node", "Timestamp"].forEach((h) => {
        const th = document.createElement("th");
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      d.events.forEach((ev) => {
        const tr = document.createElement("tr");
        if (focusNode && ev.node_id === focusNode) tr.className = "row-highlighted";
        ["#" + ev.run_seq, ev.type, ev.node_id || "—", ev.timestamp].forEach((v, i) => {
          const td = document.createElement("td");
          if (i !== 1) td.className = "mono muted";
          else td.className = "mono";
          td.textContent = v;
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      wrap.appendChild(tbl);
      box.appendChild(wrap);
    } else if (tab === "tools") {
      if (!d.tools.length) {
        const empty = document.createElement("div");
        empty.className = "empty-inline";
        empty.textContent = "No tool operations recorded for this run.";
        box.appendChild(empty);
        return;
      }
      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      const tbl = document.createElement("table");
      tbl.className = "data-table";
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      ["Tool", "Node", "Fence", "Operation", "State", "Reason"].forEach((h) => {
        const th = document.createElement("th");
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      d.tools.forEach((op) => {
        const tr = document.createElement("tr");
        if (focusNode === op.node_id) tr.className = "row-highlighted";
        const td1 = document.createElement("td");
        td1.className = "mono";
        td1.textContent = op.tool;
        const td2 = document.createElement("td");
        td2.className = "mono";
        td2.textContent = op.node_id;
        const td3 = document.createElement("td");
        td3.className = "mono muted";
        td3.textContent = String(op.fence);
        const td4 = document.createElement("td");
        td4.className = "mono muted";
        td4.textContent = op.operation_id.slice(0, 12);
        const td5 = document.createElement("td");
        td5.appendChild(statusIndicator(op.state));
        const td6 = document.createElement("td");
        td6.className = "mono muted";
        td6.textContent = op.reason || "—";
        tr.append(td1, td2, td3, td4, td5, td6);
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      wrap.appendChild(tbl);
      box.appendChild(wrap);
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
        refreshRuns().catch((err) => toast(err.message, "err"));
      }
      state.lastDiagnosis = null;
      state.selectedRunData = { run, steps, events, tools, checkpoints, traces, spec: wf.spec };
      $("selected-run-title").textContent = run.workflow_id + " (" + run.id.slice(0, 8) + ") — " + run.status;
      $("selected-run-meta").textContent = "rev " + run.revision.slice(0, 12) + " · " + steps.length + " steps · " + checkpoints.length + " checkpoints · click node to focus";
      renderRunMiniDag(wf.spec, steps);
      renderSelectedStepBanner();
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
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const t = document.createElement("span");
      t.className = "ledger-title mono";
      t.textContent = w.workflow_id;
      const s = document.createElement("span");
      s.className = "ledger-sub mono";
      s.textContent = w.revision.slice(0, 12) + " · " + w.node_count + " nodes";
      meta.append(t, s);
      const actions = document.createElement("div");
      actions.className = "toolbar";
      const loadBtn = document.createElement("button");
      loadBtn.className = "btn btn-xs";
      loadBtn.type = "button";
      loadBtn.textContent = "Load";
      loadBtn.addEventListener("click", async () => {
        const full = await api("GET", "/api/v1/workflows/" + w.workflow_id + "/revisions/" + w.revision);
        $("wf-id").value = full.workflow_id;
        state.positions = computeAutoLayout(full.spec);
        state.selectedNodeId = null;
        writeEditorSpec(full.spec);
        openInspectorTab("node");
        toast("Loaded " + full.workflow_id, "ok");
      });
      const expBtn = document.createElement("button");
      expBtn.className = "btn btn-xs";
      expBtn.type = "button";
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
      row.append(meta, actions);
      list.appendChild(row);
    });
    [evalSel, schedSel].forEach((sel, i) => {
      if (Array.from(sel.options).some((o) => o.value === selected[i])) sel.value = selected[i];
    });
    if (!wfs.length) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "Publish a workflow revision to store it here.";
      list.appendChild(empty);
    }
  }

  async function runOfflineDemoNow() {
    const rev = await api("POST", "/api/v1/workflows/release-review/revisions", TEMPLATES.release_review);
    const run = await api("POST", "/api/v1/runs", { workflow_id: "release-review", revision: rev.revision }, { "Idempotency-Key": randomKey("demo") });
    toast("Started offline demo run " + run.id.slice(0, 8), "ok");
    await showRun(run.id);
  }

  async function refreshOverview() {
    const [metrics, tools, runs] = await Promise.all([
      api("GET", "/api/v1/metrics"),
      api("GET", "/api/v1/tools"),
      api("GET", "/api/v1/runs?limit=10"),
    ]);
    state.tools = tools;
    const pendingAppr = (metrics.approvals_by_status && metrics.approvals_by_status.pending) || 0;
    const badge = $("nav-approval-badge");
    badge.textContent = String(pendingAppr);
    badge.classList.toggle("hidden", !pendingAppr);

    const grid = $("metrics-grid");
    grid.textContent = "";
    const succeeded = (metrics.runs_by_status && metrics.runs_by_status.succeeded) || 0;
    const failed = (metrics.runs_by_status && metrics.runs_by_status.failed) || 0;
    const costLabel = formatNanos(metrics.model_charged_nanos);
    const kpis = [
      ["Total Runs", metrics.runs_total, succeeded + " ok · " + failed + " failed"],
      ["Step Attempts", metrics.step_attempts_total, metrics.avg_step_duration_ms !== null ? "Avg " + metrics.avg_step_duration_ms + " ms" : "No timings yet"],
      ["Tool Operations", metrics.tool_operations_total, ((metrics.tool_operations_by_state && metrics.tool_operations_by_state.succeeded) || 0) + " succeeded"],
      ["Pending Approvals", pendingAppr, metrics.artifacts_total + " SHA-256 artifacts"],
      ["Gateway Tokens", metrics.model_charged_tokens, "Est. cost " + costLabel],
    ];
    kpis.forEach(([title, val, sub]) => {
      const cell = document.createElement("div");
      cell.className = "kpi-cell";
      const lbl = document.createElement("div");
      lbl.className = "kpi-label";
      lbl.textContent = title;
      const v = document.createElement("div");
      v.className = "kpi-val";
      v.textContent = String(val);
      const s = document.createElement("div");
      s.className = "kpi-sub";
      s.textContent = sub;
      cell.append(lbl, v, s);
      grid.appendChild(cell);
    });

    const outcomes = $("outcomes");
    outcomes.replaceChildren();
    outcomes.classList.remove("hidden");
    if (metrics.runs_total) {
      const strip = document.createElementNS(SVG_NS, "svg");
      strip.setAttribute("viewBox", "0 0 100 2");
      strip.setAttribute("preserveAspectRatio", "none");
      strip.setAttribute("class", "outcome-bar-svg");
      strip.setAttribute("aria-hidden", "true");
      const legend = document.createElement("div");
      legend.className = "toolbar";
      const colorByKind = { ok: "var(--ok)", warn: "var(--warn)", err: "var(--err)", info: "var(--accent)", muted: "var(--text-muted)" };
      let offset = 0;
      Object.entries(metrics.runs_by_status).sort().forEach(([status, total]) => {
        if (!total) return;
        legend.appendChild(statusIndicator(status, status + " · " + total));
        const chunk = document.createElementNS(SVG_NS, "rect");
        chunk.setAttribute("fill", colorByKind[statusKind(status)]);
        chunk.setAttribute("x", String(offset));
        const width = (total / metrics.runs_total) * 100;
        chunk.setAttribute("width", String(width));
        chunk.setAttribute("height", "2");
        strip.appendChild(chunk);
        offset += width;
      });
      outcomes.append(strip, legend);
    } else {
      const msg = document.createElement("div");
      msg.className = "toolbar";
      const txt = document.createElement("span");
      txt.className = "muted";
      txt.textContent = "Workspace is empty. Execute the zero-credit offline checklist demo or open Workflow Studio.";
      const quickBtn = document.createElement("button");
      quickBtn.id = "quick-offline-demo";
      quickBtn.className = "btn btn-primary btn-xs";
      quickBtn.type = "button";
      quickBtn.textContent = "Run Offline Demo Now";
      quickBtn.addEventListener("click", async () => {
        quickBtn.disabled = true;
        try { await runOfflineDemoNow(); }
        catch (err) { toast(err.message, "err"); }
        finally { quickBtn.disabled = false; }
      });
      msg.append(txt, quickBtn);
      outcomes.appendChild(msg);
    }

    $("tools-count").textContent = String(tools.length);
    const tList = $("tools-list");
    tList.textContent = "";
    tools.forEach((t) => {
      const row = document.createElement("div");
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const nm = document.createElement("span");
      nm.className = "ledger-title mono";
      nm.textContent = t.name;
      const sb = document.createElement("span");
      sb.className = "ledger-sub mono";
      sb.textContent = t.effect + " · " + t.digest.slice(0, 12);
      meta.append(nm, sb);
      row.append(meta, statusIndicator(t.enabled ? "active" : "disabled"));
      tList.appendChild(row);
    });

    $("overview-runs-count").textContent = String(runs.length);
    const tbody = $("overview-runs-list");
    tbody.textContent = "";
    if (!runs.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 4;
      td.className = "empty-cell";
      td.textContent = "No runs yet.";
      tr.appendChild(td);
      tbody.appendChild(tr);
    } else {
      runs.forEach((r) => {
        const tr = document.createElement("tr");
        const tdSt = document.createElement("td");
        tdSt.appendChild(statusIndicator(r.status));
        const tdWf = document.createElement("td");
        tdWf.className = "mono";
        tdWf.textContent = r.workflow_id;
        const tdId = document.createElement("td");
        tdId.className = "mono muted";
        tdId.textContent = r.id.slice(0, 12);
        const tdAct = document.createElement("td");
        tdAct.className = "col-right";
        const inspect = document.createElement("button");
        inspect.className = "btn btn-xs";
        inspect.type = "button";
        inspect.textContent = "Inspect";
        inspect.addEventListener("click", () => showRun(r.id));
        tdAct.appendChild(inspect);
        tr.append(tdSt, tdWf, tdId, tdAct);
        tbody.appendChild(tr);
      });
    }
  }

  async function refreshRuns() {
    const runs = await api("GET", "/api/v1/runs?limit=50");
    state.runs = runs;
    const filter = $("runs-status-filter").value;
    const filtered = filter ? runs.filter((r) => r.status === filter) : runs;
    $("runs-count").textContent = String(filtered.length);
    const list = $("runs-list");
    list.textContent = "";
    if (!filtered.length) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "No matching runs in the latest 50.";
      list.appendChild(empty);
      return;
    }
    filtered.forEach((r) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "run-row" + (state.selectedRunId === r.id ? " selected" : "");
      const top = document.createElement("div");
      top.className = "run-row-top";
      const wf = document.createElement("span");
      wf.className = "run-row-wf mono";
      wf.textContent = r.workflow_id;
      top.append(wf, statusIndicator(r.status));
      const sub = document.createElement("span");
      sub.className = "mono small muted";
      sub.textContent = r.id.slice(0, 12);
      row.append(top, sub);
      row.addEventListener("click", () => showRun(r.id));
      list.appendChild(row);
    });
  }

  async function refreshApprovals() {
    const statusFilter = $("approvals-filter").value;
    const path = statusFilter ? "/api/v1/approvals?status=" + statusFilter : "/api/v1/approvals";
    const [apprs, arts] = await Promise.all([api("GET", path), api("GET", "/api/v1/artifacts")]);
    $("approvals-count").textContent = String(apprs.length);
    if (!statusFilter || statusFilter === "pending") {
      const pending = apprs.filter((a) => a.status === "pending").length;
      $("nav-approval-badge").textContent = String(pending);
      $("nav-approval-badge").classList.toggle("hidden", !pending);
    }
    const aList = $("approvals-list");
    aList.textContent = "";
    if (!apprs.length) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "No approvals match this filter.";
      aList.appendChild(empty);
    }
    apprs.forEach((a) => {
      const row = document.createElement("div");
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const t = document.createElement("span");
      t.className = "ledger-title mono";
      t.textContent = a.action + " @ " + a.node_id;
      const s = document.createElement("span");
      s.className = "ledger-sub mono";
      s.textContent = "run " + a.run_id.slice(0, 10) + (a.reason ? " · " + a.reason : "");
      meta.append(t, s);
      const right = document.createElement("div");
      right.className = "toolbar";
      right.appendChild(statusIndicator(a.status));
      if (a.status === "pending") {
        const reasonIn = document.createElement("input");
        reasonIn.type = "text";
        reasonIn.placeholder = "Optional reason";
        reasonIn.setAttribute("aria-label", "Decision reason for " + a.node_id);
        const okBtn = document.createElement("button");
        okBtn.className = "btn btn-primary btn-xs";
        okBtn.type = "button";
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
        noBtn.className = "btn btn-danger btn-xs";
        noBtn.type = "button";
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
        right.append(reasonIn, okBtn, noBtn);
      }
      row.append(meta, right);
      aList.appendChild(row);
    });

    const artList = $("artifacts-list");
    artList.textContent = "";
    if (!arts.length) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "Approved workspace artifacts will appear here.";
      artList.appendChild(empty);
    }
    arts.forEach((art) => {
      const row = document.createElement("div");
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const t = document.createElement("span");
      t.className = "ledger-title mono";
      t.textContent = art.name;
      const s = document.createElement("span");
      s.className = "ledger-sub mono";
      s.textContent = art.size_bytes + " B · sha256:" + art.sha256.slice(0, 12);
      meta.append(t, s);
      const btn = document.createElement("button");
      btn.className = "btn btn-xs";
      btn.type = "button";
      btn.textContent = "View";
      btn.addEventListener("click", async () => {
        const full = await api("GET", "/api/v1/artifacts/" + art.id);
        state.selectedArtifact = full;
        $("copy-artifact-btn").classList.remove("hidden");
        $("artifact-detail").textContent = JSON.stringify(full, null, 2);
      });
      row.append(meta, btn);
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
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const t = document.createElement("span");
      t.className = "ledger-title mono";
      t.textContent = e.suite_name;
      const s = document.createElement("span");
      s.className = "ledger-sub mono";
      s.textContent = e.workflow_id + " · " + e.passed_cases + "/" + e.total_cases + " passed · score " + e.score;
      meta.append(t, s);
      row.append(meta, statusIndicator(e.score === 1 ? "ok" : "warn"));
      eList.appendChild(row);
    });
    $("compare-eval-btn").disabled = !evals.length;
    if (!evals.length) {
      [baseSel, candSel].forEach((sel) => {
        const o = document.createElement("option");
        o.value = "";
        o.textContent = "No evals yet";
        sel.appendChild(o);
      });
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "No evaluation runs yet.";
      eList.appendChild(empty);
    }

    $("traces-count").textContent = String(traces.length);
    const tbody = $("traces-list");
    tbody.textContent = "";
    if (!traces.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 5;
      td.className = "empty-cell";
      td.textContent = "No trace spans recorded yet.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    traces.slice(0, 60).forEach((sp) => {
      const tr = document.createElement("tr");
      const td1 = document.createElement("td");
      td1.appendChild(statusIndicator(sp.status));
      const td2 = document.createElement("td");
      td2.className = "mono muted";
      td2.textContent = sp.kind;
      const td3 = document.createElement("td");
      td3.className = "mono";
      td3.textContent = sp.name;
      const td4 = document.createElement("td");
      td4.className = "mono muted";
      td4.textContent = sp.trace_id.slice(0, 12);
      const td5 = document.createElement("td");
      td5.className = "mono col-right";
      td5.textContent = sp.duration_ms + " ms";
      tr.append(td1, td2, td3, td4, td5);
      tbody.appendChild(tr);
    });
  }

  function renderProviderUsageChart(analytics) {
    const container = $("gw-usage-chart");
    container.textContent = "";
    const items = (analytics && analytics.by_provider) || [];
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "No provider calls recorded in SQL ledger yet. Chart renders automatically from real usage.";
      container.appendChild(empty);
      return;
    }
    const maxTok = Math.max(1, ...items.map((p) => p.total_tokens || 0));
    const rowH = 26;
    const h = items.length * rowH + 14;
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 460 " + h);
    svg.setAttribute("class", "chart-svg");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Provider token usage bar chart");

    items.forEach((p, idx) => {
      const y = 8 + idx * rowH;
      const label = document.createElementNS(SVG_NS, "text");
      label.setAttribute("x", "0");
      label.setAttribute("y", String(y + 12));
      label.setAttribute("fill", "var(--text-secondary)");
      label.setAttribute("font-size", "11");
      label.setAttribute("font-family", "var(--font-mono)");
      label.textContent = p.provider.slice(0, 16);
      svg.appendChild(label);

      const bgBar = document.createElementNS(SVG_NS, "rect");
      bgBar.setAttribute("x", "124");
      bgBar.setAttribute("y", String(y + 3));
      bgBar.setAttribute("width", "236");
      bgBar.setAttribute("height", "12");
      bgBar.setAttribute("rx", "2");
      bgBar.setAttribute("fill", "var(--surface-subtle)");
      svg.appendChild(bgBar);

      const fillW = Math.max(3, Math.round((p.total_tokens / maxTok) * 236));
      const bar = document.createElementNS(SVG_NS, "rect");
      bar.setAttribute("x", "124");
      bar.setAttribute("y", String(y + 3));
      bar.setAttribute("width", String(fillW));
      bar.setAttribute("height", "12");
      bar.setAttribute("rx", "2");
      bar.setAttribute("fill", "var(--accent)");
      svg.appendChild(bar);

      const val = document.createElementNS(SVG_NS, "text");
      val.setAttribute("x", "368");
      val.setAttribute("y", String(y + 12));
      val.setAttribute("fill", "var(--text)");
      val.setAttribute("font-size", "10.5");
      val.setAttribute("font-family", "var(--font-mono)");
      val.textContent = p.total_tokens + " tok (" + p.total_attempts + ")";
      svg.appendChild(val);
    });
      container.appendChild(svg);
      const cap = document.createElement("div");
      cap.className = "chart-caption mono";
      cap.textContent = items.length + " active provider(s) · " + analytics.total_tokens + " total tokens · " +
        analytics.total_requests + " request(s) · " + formatUsd(analytics.cost_usd);
      container.appendChild(cap);
    }

  function renderGatewayCatalog() {
    const tbody = $("gateway-catalog-body");
    tbody.textContent = "";
    const healthByProv = Object.fromEntries(state.gatewayHealth.map((h) => [h.provider, h]));
    const rows = [];
    state.gatewayRoutes.forEach((rt) => {
      rt.candidates.forEach((c) => {
        rows.push({ route: rt, cap: c, health: healthByProv[c.provider] });
      });
    });

    const filtered = rows.filter(({ cap }) => {
      if (state.gatewayFilter === "free") return cap.is_free;
      if (state.gatewayFilter === "local") return cap.local;
      if (state.gatewayFilter === "tools") return cap.tools;
      if (state.gatewayFilter === "structured") return cap.structured;
      return true;
    });

    if (!filtered.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 8;
      td.className = "empty-cell";
      td.textContent = rows.length ? "No configured candidates match this capability filter." : "Model Gateway disabled or no routes configured.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    filtered.forEach(({ route, cap, health }) => {
      const tr = document.createElement("tr");
      const tdH = document.createElement("td");
      tdH.appendChild(statusIndicator(health ? health.status : "healthy"));
      const tdP = document.createElement("td");
      tdP.className = "mono";
      tdP.textContent = cap.provider;
      const tdM = document.createElement("td");
      tdM.className = "mono";
      tdM.textContent = cap.model;
      const tdR = document.createElement("td");
      tdR.className = "mono muted";
      tdR.textContent = route.name + " · " + route.default_mode;
      const tdF = document.createElement("td");
      if (cap.is_free) tdF.appendChild(tagInline("FREE $0", "free"));
      else if (cap.input_nanos === null || cap.output_nanos === null) tdF.appendChild(tagInline("UNPRICED", "warn"));
      else tdF.textContent = cap.input_nanos + "/" + cap.output_nanos + " n$/tok";
      const tdCtx = document.createElement("td");
      tdCtx.className = "mono muted";
      tdCtx.textContent = String(cap.context_tokens);
      const tdCap = document.createElement("td");
      tdCap.className = "mono muted";
      tdCap.textContent = [cap.local ? "local" : "public", cap.tools ? "tools" : "", cap.structured ? "json" : ""].filter(Boolean).join(" · ");
      const tdRpm = document.createElement("td");
      tdRpm.className = "mono muted col-right";
      tdRpm.textContent = health
        ? (health.recent_rpm + (health.rpm_limit ? "/" + health.rpm_limit : "") + " · " + health.rate_limit_hits + " 429s")
        : "—";
      tr.append(tdH, tdP, tdM, tdR, tdF, tdCtx, tdCap, tdRpm);
      tbody.appendChild(tr);
    });
  }

  let gatewayRefresh = 0;
  async function refreshGateway() {
    const generation = ++gatewayRefresh;
    const banner = $("gateway-state-banner");
    const bBox = $("gateway-budget-box");
    const aBox = $("gateway-analytics-box");
    const pBody = $("gw-presets-list");
    const routeSel = $("gw-explain-route");

    try {
      const presets = await api("GET", "/api/v1/models/presets");
      if (generation !== gatewayRefresh) return;
      pBody.replaceChildren();
      presets.forEach((pr) => {
        const tr = document.createElement("tr");
        const td1 = document.createElement("td");
        td1.textContent = pr.name;
        const td2 = document.createElement("td");
        td2.className = "mono";
        td2.textContent = pr.family;
        const td3 = document.createElement("td");
        td3.appendChild(tagInline(pr.local ? "local" : pr.tier, pr.local || pr.tier === "free" ? "free" : ""));
        const td4 = document.createElement("td");
        td4.className = "mono muted";
        td4.textContent = pr.example_model;
        const td5 = document.createElement("td");
        td5.className = "muted small";
        td5.textContent = pr.notes;
        const td6 = document.createElement("td");
        td6.className = "col-right";
        const cpBtn = document.createElement("button");
        cpBtn.className = "btn btn-xs";
        cpBtn.type = "button";
        cpBtn.textContent = "Copy JSON";
        cpBtn.addEventListener("click", async () => {
          const snippet = JSON.stringify(pr.example_config, null, 2);
          try {
            await navigator.clipboard.writeText(snippet);
            toast("Copied " + pr.id + " snippet", "ok");
          } catch (_) {
            $("gw-estimate-out").textContent = snippet;
            toast("Loaded " + pr.id + " snippet into output box", "ok");
          }
        });
        td6.appendChild(cpBtn);
        tr.append(td1, td2, td3, td4, td5, td6);
        pBody.appendChild(tr);
      });
    } catch (_) {
      if (generation !== gatewayRefresh) return;
      pBody.replaceChildren();
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "empty-cell";
      td.textContent = "Connect to browse local and free-tier provider presets.";
      tr.appendChild(td);
      pBody.appendChild(tr);
    }

    try {
      const [routes, budget, health, analytics] = await Promise.all([
        api("GET", "/api/v1/models/routes"),
        api("GET", "/api/v1/models/budget"),
        api("GET", "/api/v1/models/health"),
        api("GET", "/api/v1/models/analytics"),
      ]);
      if (generation !== gatewayRefresh) return;
      const selected = routeSel.value;
      routeSel.replaceChildren();
      bBox.replaceChildren();
      aBox.replaceChildren();
      state.gatewayRoutes = routes;
      state.gatewayHealth = health;
      $("gw-explain-btn").disabled = false;
      $("discover-models-btn").disabled = false;
      banner.textContent = "Model Gateway active (" + routes.length + " operator route(s) configured). Unknown pricing is never treated as free.";

      const bars = [
        ["Calls", budget.charged_calls, budget.charged_calls + budget.remaining_calls],
        ["Tokens", budget.charged_tokens, budget.charged_tokens + budget.remaining_tokens],
      ];
      if (budget.cost_capped && budget.charged_nanos !== null && budget.remaining_nanos !== null) {
        const charged = BigInt(budget.charged_nanos);
        bars.push(["Budget (nanos)", charged, charged + BigInt(budget.remaining_nanos)]);
      } else if (budget.cost_capped) {
        bBox.textContent = "Budget locked. Unknown costs block new charges.";
      }
      bars.forEach(([label, used, total]) => {
        const pct = total > 0 ? Math.min(100, Math.round((Number(used) / Number(total)) * 100)) : 0;
        const wrap = document.createElement("div");
        const head = document.createElement("div");
        head.className = "meter-head";
        const lEl = document.createElement("span");
        lEl.className = "muted";
        lEl.textContent = label;
        const rEl = document.createElement("span");
        rEl.className = "mono";
        rEl.textContent = total === 0n && label === "Budget (nanos)"
          ? "$0 hard cap"
          : used + " / " + total + " (" + pct + "%)";
        head.append(lEl, rEl);
        const track = document.createElementNS(SVG_NS, "svg");
        track.setAttribute("viewBox", "0 0 100 6");
        track.setAttribute("preserveAspectRatio", "none");
        track.setAttribute("class", "progress-wrap");
        const fill = document.createElementNS(SVG_NS, "rect");
        fill.setAttribute("x", "0");
        fill.setAttribute("y", "0");
        fill.setAttribute("width", String(pct));
        fill.setAttribute("height", "6");
        fill.setAttribute("fill", pct >= 85 ? "var(--warn)" : "var(--accent)");
        track.appendChild(fill);
        wrap.append(head, track);
        bBox.appendChild(wrap);
      });

      [
        ["Requests", String(analytics.total_requests)],
        ["Fallbacks", String(analytics.fallback_requests)],
        ["429 Hits", String(analytics.rate_limited_attempts)],
        ["Tokens", String(analytics.total_tokens)],
        ["Est. Cost", formatUsd(analytics.cost_usd)],
      ].forEach(([k, v]) => {
        const kv = document.createElement("div");
        kv.className = "metric-kv";
        const kEl = document.createElement("span");
        kEl.className = "metric-k";
        kEl.textContent = k;
        const vEl = document.createElement("span");
        vEl.className = "metric-v";
        vEl.textContent = v;
        kv.append(kEl, vEl);
        aBox.appendChild(kv);
      });

      renderProviderUsageChart(analytics);
      renderGatewayCatalog();

      routes.forEach((rt) => {
        const opt = document.createElement("option");
        opt.value = rt.name + "|" + rt.classification;
        opt.textContent = rt.name + " (" + rt.classification + " · " + rt.default_mode + ")";
        routeSel.appendChild(opt);
      });
      if (Array.from(routeSel.options).some((option) => option.value === selected)) routeSel.value = selected;
    } catch (_) {
      if (generation !== gatewayRefresh) return;
      routeSel.replaceChildren();
      bBox.replaceChildren();
      aBox.replaceChildren();
      state.gatewayRoutes = [];
      state.gatewayHealth = [];
      renderProviderUsageChart(null);
      renderGatewayCatalog();
      $("gw-explain-btn").disabled = true;
      $("discover-models-btn").disabled = true;
      banner.textContent = "Model Gateway is disabled on this server. Restart with --enable-gateway and private gateway.json for live routing; token preflight and presets below remain available.";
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
    if (!scheds.length) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "No recurring schedules created yet.";
      sList.appendChild(empty);
    }
    scheds.forEach((s) => {
      const row = document.createElement("div");
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const t = document.createElement("span");
      t.className = "ledger-title mono";
      t.textContent = s.name;
      const sb = document.createElement("span");
      sb.className = "ledger-sub mono";
      sb.textContent = (s.cron ? "cron: " + s.cron : "every " + s.interval_seconds + "s") + " · runs=" + s.run_count;
      meta.append(t, sb);
      const actions = document.createElement("div");
      actions.className = "toolbar";
      actions.appendChild(statusIndicator(s.status));
      if (s.status === "active" || s.status === "paused") {
        const trig = document.createElement("button");
        trig.className = "btn btn-xs";
        trig.type = "button";
        trig.textContent = "Run Now";
        trig.addEventListener("click", async () => {
          try {
            const run = await api("POST", "/api/v1/schedules/" + s.id + "/trigger");
            toast("Triggered run " + run.id.slice(0, 8), "ok");
            await refreshSchedulesAndMemory();
          } catch (err) { toast(err.message, "err"); }
        });
        const toggle = document.createElement("button");
        toggle.className = "btn btn-xs";
        toggle.type = "button";
        toggle.textContent = s.status === "active" ? "Pause" : "Resume";
        toggle.addEventListener("click", async () => {
          const act = s.status === "active" ? "pause" : "resume";
          await api("POST", "/api/v1/schedules/" + s.id + "/" + act);
          await refreshSchedulesAndMemory();
        });
        const cancel = document.createElement("button");
        cancel.className = "btn btn-danger btn-xs";
        cancel.type = "button";
        cancel.textContent = "Cancel";
        cancel.addEventListener("click", async () => {
          const ok = await confirmAction("Cancel schedule?", "Schedule '" + s.name + "' will be permanently cancelled.", "Cancel Schedule");
          if (!ok) return;
          await api("POST", "/api/v1/schedules/" + s.id + "/cancel");
          await refreshSchedulesAndMemory();
        });
        actions.append(trig, toggle, cancel);
      }
      row.append(meta, actions);
      sList.appendChild(row);
    });

    renderMemoryList(mems);
  }

  function renderMemoryList(items) {
    const list = $("mem-list");
    list.textContent = "";
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "No private memory records stored.";
      list.appendChild(empty);
      return;
    }
    items.forEach((m) => {
      const row = document.createElement("div");
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const t = document.createElement("span");
      t.className = "ledger-title";
      t.textContent = m.content;
      const s = document.createElement("span");
      s.className = "ledger-sub mono";
      s.textContent = "source=" + m.source + " · rev=" + m.revision + (m.indexable ? " · indexable" : "");
      meta.append(t, s);
      const del = document.createElement("button");
      del.className = "btn btn-danger btn-xs";
      del.type = "button";
      del.textContent = "Delete";
      del.addEventListener("click", async () => {
        const ok = await confirmAction("Delete memory record?", "Remove private memory item " + m.id.slice(0, 10) + "?", "Delete");
        if (!ok) return;
        try {
          await api("DELETE", "/api/v1/memory/" + m.id, undefined, { "If-Match": '"' + m.revision + '"' });
          toast("Deleted memory record", "ok");
          await refreshSchedulesAndMemory();
        } catch (err) { toast(err.message, "err"); }
      });
      row.append(meta, del);
      list.appendChild(row);
    });
  }

  async function refreshSecurity() {
    const [status, policy, mcps] = await Promise.all([
      api("GET", "/api/v1/sandbox/status"),
      api("GET", "/api/v1/sandbox/policy"),
      api("GET", "/api/v1/mcp/servers"),
    ]);
    const sum = $("sandbox-summary");
    sum.textContent = "";
    [
      ["Backend", status.backend || "unavailable"],
      ["Available", status.available ? "yes" : "no (fail-closed)"],
      ["Network", policy.allow_network ? "enabled" : "disabled"],
      ["Timeout", (policy.timeout_seconds ?? "—") + " s"],
      ["CPU / Mem", (policy.max_cpu_seconds ?? "—") + "s / " + (policy.max_memory_mb ?? "—") + " MB"],
    ].forEach(([k, v]) => {
      const kv = document.createElement("div");
      kv.className = "metric-kv";
      const kEl = document.createElement("span");
      kEl.className = "metric-k";
      kEl.textContent = k;
      const vEl = document.createElement("span");
      vEl.className = "metric-v";
      vEl.textContent = v;
      kv.append(kEl, vEl);
      sum.appendChild(kv);
    });
    $("sandbox-box").textContent = JSON.stringify({ status, policy }, null, 2);

    const mList = $("mcp-servers-list");
    mList.textContent = "";
    if (!mcps.length) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "No external MCP client servers activated (--enable-mcp with private mcp.json).";
      mList.appendChild(empty);
      return;
    }
    mcps.forEach((srv) => {
      const row = document.createElement("div");
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const t = document.createElement("span");
      t.className = "ledger-title mono";
      t.textContent = srv.name + " (" + srv.transport + ")";
      const s = document.createElement("span");
      s.className = "ledger-sub mono";
      s.textContent = "tools: " + srv.tools.map((x) => x.name).join(", ");
      meta.append(t, s);
      row.append(meta, statusIndicator(srv.enabled ? "active" : "disabled"));
      mList.appendChild(row);
    });
  }

  // AGENT STUDIO LOGIC
  function parseStructuredFields(raw) {
    const text = (raw || "").trim();
    if (!text) return null;
    const fields = {};
    const validTypes = new Set(["string", "integer", "boolean", "number"]);
    for (const part of text.split(",")) {
      const piece = part.trim();
      if (!piece) continue;
      const [name, typ] = piece.split(":").map((s) => s.trim());
      if (!name || !/^[a-zA-Z_][a-zA-Z0-9_]{0,63}$/.test(name) || !validTypes.has(typ)) {
        throw new Error("Invalid structured field '" + piece + "'. Use name:string|integer|boolean|number.");
      }
      fields[name] = typ;
    }
    return Object.keys(fields).length ? { fields } : null;
  }

  function formatStructuredFields(obj) {
    if (!obj || !obj.fields) return "";
    return Object.entries(obj.fields).map(([k, v]) => k + ":" + v).join(", ");
  }

  function updateAgentProviderOptions(selectedRoute, selectedProvider) {
    const sel = $("ag-provider");
    sel.replaceChildren();
    const defOpt = document.createElement("option");
    defOpt.value = "";
    defOpt.textContent = "(route policy decides)";
    sel.appendChild(defOpt);
    const rt = state.gatewayRoutes.find((r) => r.name === selectedRoute);
    if (rt) {
      rt.candidates.forEach((c) => {
        const o = document.createElement("option");
        o.value = c.provider;
        o.textContent = c.provider + " · " + c.model + (c.is_free ? " [FREE]" : "");
        sel.appendChild(o);
      });
    }
    if (selectedProvider && Array.from(sel.options).some((o) => o.value === selectedProvider)) {
      sel.value = selectedProvider;
    }
  }

  function renderAgentToolsChecklist(selectedTools) {
    const box = $("ag-tools-box");
    box.replaceChildren();
    const chosen = new Set(selectedTools || []);
    const catalog = state.tools.length ? state.tools : [
      { name: "read_notes", effect: "read", digest: "", enabled: true },
      { name: "mark_review", effect: "local_marker", digest: "", enabled: true },
    ];
    catalog.forEach((t) => {
      const lbl = document.createElement("label");
      lbl.className = "check-inline";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.dataset.agTool = t.name;
      cb.dataset.agDigest = t.digest || "";
      cb.checked = chosen.has(t.name);
      const txt = document.createElement("span");
      txt.className = "mono";
      txt.textContent = t.name + " (" + t.effect + (t.enabled ? "" : ", off") + ")";
      lbl.append(cb, txt);
      box.appendChild(lbl);
    });
  }

  function collectAgentSpecFromForm() {
    const execMode = $("ag-exec-mode").value;
    const route = $("ag-route").value.trim() || null;
    const prov = $("ag-provider").value.trim() || null;
    const tempRaw = $("ag-temp").value.trim();
    const ctxRaw = $("ag-ctx").value.trim();
    const maxCostRaw = $("ag-max-cost").value.trim();
    const memQuery = $("ag-mem-query").value.trim() || null;
    const structured = parseStructuredFields($("ag-schema").value);

    const caps = Array.from(document.querySelectorAll("[data-ag-cap]"))
      .filter((el) => el.checked)
      .map((el) => el.dataset.agCap);
    const selectedToolEls = Array.from(document.querySelectorAll("[data-ag-tool]"))
      .filter((el) => el.checked);
    const tools = selectedToolEls.map((el) => el.dataset.agTool);
    const toolRevisions = {};
    selectedToolEls.forEach((el) => {
      const name = el.dataset.agTool;
      if ((name.startsWith("plugin_") || name.startsWith("mcp_")) && el.dataset.agDigest) {
        toolRevisions[name] = el.dataset.agDigest;
      }
    });

    if (structured && !caps.includes("structured_output")) caps.push("structured_output");
    if ($("ag-mem-enabled").checked && !caps.includes("memory_read")) caps.push("memory_read");
    if ($("ag-mem-autosave").checked && !caps.includes("memory_write")) caps.push("memory_write");
    if (tools.includes("publish_report") && !caps.includes("workspace_artifact")) caps.push("workspace_artifact");
    if (tools.includes("mark_review") && !caps.includes("local_marker")) caps.push("local_marker");
    if (!caps.length) caps.push("read");

    const tags = $("ag-tags").value.split(",").map((s) => s.trim()).filter(Boolean).slice(0, 8);
    const spec = {
      schema_version: 1,
      name: $("ag-name").value.trim(),
      description: $("ag-desc").value.trim(),
      role: $("ag-role").value.trim(),
      instructions: $("ag-instructions").value.trim(),
      execution_mode: execMode,
      model_route: route,
      provider_override: prov,
      routing_mode: $("ag-routing-mode").value,
      allow_paid: $("ag-allow-paid").checked,
      temperature: tempRaw === "" ? null : Number(tempRaw),
      max_context_tokens: ctxRaw === "" ? null : Number(ctxRaw),
      max_output_tokens: Number($("ag-max-out").value) || 512,
      memory: {
        enabled: $("ag-mem-enabled").checked,
        mode: $("ag-mem-mode").value,
        max_results: Number($("ag-mem-results").value) || 3,
        auto_save_summary: $("ag-mem-autosave").checked,
        default_query: memQuery,
      },
      tools,
      tool_revisions: toolRevisions,
      capabilities: caps,
      approval: {
        require_approval: $("ag-require-approval").checked,
        approval_tools: tools.includes("publish_report") ? ["publish_report"] : [],
        ttl_seconds: 3600,
      },
      budget: {
        max_tokens_per_run: Number($("ag-max-tokens").value) || 4096,
        max_cost_nanos_per_run: maxCostRaw === "" ? null : Number(maxCostRaw),
        max_tool_calls: Number($("ag-max-tools").value) || (tools.length ? 2 : 0),
        max_steps: Number($("ag-max-steps").value) || 4,
        timeout_seconds: Number($("ag-timeout").value) || 60,
      },
      structured_output: structured,
      tags,
    };
    return spec;
  }

  function populateAgentForm(rev) {
    const s = rev.spec;
    state.selectedAgentId = rev.agent_id;
    state.selectedAgentRevision = rev.revision;
    $("ag-id").value = rev.agent_id;
    $("ag-version-tag").textContent = "v" + rev.version + " · " + rev.revision.slice(0, 8);
    $("ag-name").value = s.name;
    $("ag-role").value = s.role;
    $("ag-desc").value = s.description || "";
    $("ag-tags").value = (s.tags || []).join(", ");
    $("ag-instructions").value = s.instructions;
    $("ag-exec-mode").value = s.execution_mode;
    $("ag-run-mode-pill").textContent = s.execution_mode;
    if (s.model_route && !Array.from($("ag-route").options).some((o) => o.value === s.model_route)) {
      const o = document.createElement("option");
      o.value = s.model_route;
      o.textContent = s.model_route + " (configured)";
      $("ag-route").appendChild(o);
    }
    $("ag-route").value = s.model_route || "";
    updateAgentProviderOptions(s.model_route || "", s.provider_override || "");
    $("ag-routing-mode").value = s.routing_mode;
    $("ag-allow-paid").checked = Boolean(s.allow_paid);
    $("ag-temp").value = s.temperature != null ? String(s.temperature) : "";
    $("ag-ctx").value = s.max_context_tokens != null ? String(s.max_context_tokens) : "";
    $("ag-max-out").value = String(s.max_output_tokens || 512);
    $("ag-mem-enabled").checked = Boolean(s.memory && s.memory.enabled);
    $("ag-mem-mode").value = (s.memory && s.memory.mode) || "lexical";
    $("ag-mem-results").value = String((s.memory && s.memory.max_results) || 3);
    $("ag-mem-query").value = (s.memory && s.memory.default_query) || "";
    $("ag-mem-autosave").checked = Boolean(s.memory && s.memory.auto_save_summary);
    const capSet = new Set(s.capabilities || ["read"]);
    document.querySelectorAll("[data-ag-cap]").forEach((el) => {
      el.checked = capSet.has(el.dataset.agCap);
    });
    renderAgentToolsChecklist(s.tools || []);
    $("ag-require-approval").checked = Boolean(s.approval && s.approval.require_approval);
    $("ag-max-tokens").value = String((s.budget && s.budget.max_tokens_per_run) || 4096);
    $("ag-max-cost").value = s.budget && s.budget.max_cost_nanos_per_run != null ? String(s.budget.max_cost_nanos_per_run) : "";
    $("ag-max-tools").value = String(s.budget && s.budget.max_tool_calls != null ? s.budget.max_tool_calls : 2);
    $("ag-max-steps").value = String((s.budget && s.budget.max_steps) || 4);
    $("ag-timeout").value = String((s.budget && s.budget.timeout_seconds) || 60);
    $("ag-schema").value = formatStructuredFields(s.structured_output);
  }

  async function loadAgentRevisions(agentId) {
    const revBox = $("ag-revisions-list");
    revBox.replaceChildren();
    try {
      const revs = await api("GET", "/api/v1/agents/" + agentId + "/revisions");
      $("ag-rev-count").textContent = String(revs.length);
      revs.forEach((r) => {
        const row = document.createElement("div");
        row.className = "ledger-row";
        const meta = document.createElement("div");
        meta.className = "ledger-meta";
        const t = document.createElement("span");
        t.className = "ledger-title mono";
        t.textContent = "v" + r.version + " · " + r.revision.slice(0, 10);
        const s = document.createElement("span");
        s.className = "ledger-sub mono";
        s.textContent = r.spec.execution_mode + " · " + r.spec.routing_mode;
        meta.append(t, s);
        const btn = document.createElement("button");
        btn.className = "btn btn-xs";
        btn.type = "button";
        btn.textContent = "Load";
        btn.addEventListener("click", () => {
          populateAgentForm(r);
          toast("Loaded " + r.agent_id + " v" + r.version, "ok");
        });
        row.append(meta, btn);
        revBox.appendChild(row);
      });
    } catch (_) {
      $("ag-rev-count").textContent = "0";
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "No saved versions yet.";
      revBox.appendChild(empty);
    }
  }

  async function refreshAgentStudio() {
    const [agents, tools] = await Promise.all([
      api("GET", "/api/v1/agents"),
      api("GET", "/api/v1/tools"),
    ]);
    state.agents = agents;
    state.tools = tools;
    try {
      state.gatewayRoutes = await api("GET", "/api/v1/models/routes");
    } catch (_) {
      state.gatewayRoutes = [];
    }
    const routeSel = $("ag-route");
    const prevRoute = routeSel.value;
    routeSel.replaceChildren();
    const emptyOpt = document.createElement("option");
    emptyOpt.value = "";
    emptyOpt.textContent = "(none — offline demo)";
    routeSel.appendChild(emptyOpt);
    state.gatewayRoutes.forEach((rt) => {
      const o = document.createElement("option");
      o.value = rt.name;
      o.textContent = rt.name + " (" + rt.classification + " · " + rt.default_mode + ")";
      routeSel.appendChild(o);
    });
    if (prevRoute && Array.from(routeSel.options).some((o) => o.value === prevRoute)) {
      routeSel.value = prevRoute;
    }
    updateAgentProviderOptions(routeSel.value, $("ag-provider").value);
    const currentChecked = Array.from(document.querySelectorAll("[data-ag-tool]"))
      .filter((el) => el.checked)
      .map((el) => el.dataset.agTool);
    renderAgentToolsChecklist(currentChecked);

    const list = $("ag-list");
    list.replaceChildren();
    if (!agents.length) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "No saved agents yet. Configure the form and click Save Version.";
      list.appendChild(empty);
      return;
    }
    agents.forEach((ag) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "run-row" + (state.selectedAgentId === ag.agent_id ? " selected" : "");
      const top = document.createElement("div");
      top.className = "run-row-top";
      const nm = document.createElement("span");
      nm.className = "run-row-wf";
      nm.textContent = ag.name;
      top.append(nm, tagInline("v" + ag.version));
      const sub = document.createElement("span");
      sub.className = "mono small muted";
      sub.textContent = ag.agent_id + " · " + ag.execution_mode;
      row.append(top, sub);
      row.addEventListener("click", async () => {
        try {
          const full = await api("GET", "/api/v1/agents/" + ag.agent_id + "/revisions/" + ag.revision);
          populateAgentForm(full);
          await loadAgentRevisions(ag.agent_id);
          await refreshAgentStudioListHighlight();
        } catch (err) { toast(err.message, "err"); }
      });
      list.appendChild(row);
    });
  }

  function refreshAgentStudioListHighlight() {
    document.querySelectorAll("#ag-list .run-row").forEach((el, idx) => {
      const ag = state.agents[idx];
      if (ag) el.classList.toggle("selected", ag.agent_id === state.selectedAgentId);
    });
  }

  function agentIdInput() {
    const id = $("ag-id").value.trim();
    if (!/^[a-z0-9_-]{1,64}$/.test(id)) {
      throw new Error("Use 1–64 lowercase letters, digits, underscores or hyphens for agent_id.");
    }
    return id;
  }

  // AGENT PLAYGROUND LOGIC
  function openPlaygroundInspector(name) {
    document.querySelectorAll(".pg-itab").forEach((b) => {
      const active = b.dataset.pgItab === name;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", String(active));
    });
    document.querySelectorAll(".pg-itab-pane").forEach((p) => {
      p.classList.toggle("active", p.id === "pg-itab-" + name);
    });
  }

  function renderPlaygroundInspector() {
    const detail = state.pgDetail;
    const tBox = $("pg-timeline-box");
    const uBox = $("pg-usage-box");
    const mBox = $("pg-memory-box");
    const dBox = $("pg-diagnosis-box");
    tBox.replaceChildren();
    uBox.replaceChildren();
    mBox.replaceChildren();
    dBox.replaceChildren();

    if (!detail) {
      [tBox, uBox, mBox, dBox].forEach((b) => {
        const e = document.createElement("div");
        e.className = "empty-inline";
        e.textContent = "Select or create a session.";
        b.appendChild(e);
      });
      return;
    }

    const turns = detail.turns || [];
    const activeTurn = turns.find((t) => t.id === state.pgSelectedTurnId) || turns[turns.length - 1] || null;

    // Timeline
    if (!activeTurn || !(activeTurn.timeline || []).length) {
      const e = document.createElement("div");
      e.className = "empty-inline";
      e.textContent = "No timeline stages yet.";
      tBox.appendChild(e);
    } else {
      activeTurn.timeline.forEach((step) => {
        const row = document.createElement("div");
        row.className = "ledger-row";
        const meta = document.createElement("div");
        meta.className = "ledger-meta";
        const nm = document.createElement("span");
        nm.className = "ledger-title mono";
        nm.textContent = step.stage;
        const sb = document.createElement("span");
        sb.className = "ledger-sub";
        sb.textContent = step.detail;
        meta.append(nm, sb);
        const right = document.createElement("div");
        right.className = "toolbar";
        right.appendChild(statusIndicator(step.status));
        const ms = document.createElement("span");
        ms.className = "mono small muted";
        ms.textContent = (step.duration_ms || 0) + " ms";
        right.appendChild(ms);
        row.append(meta, right);
        tBox.appendChild(row);
      });
    }

    // Usage & Cost
    let totalIn = 0;
    let totalOut = 0;
    let totalNanos = 0n;
    let allPriced = true;
    turns.forEach((t) => {
      totalIn += Number(t.input_tokens || 0);
      totalOut += Number(t.output_tokens || 0);
      if (t.charged_nanos == null) allPriced = false;
      else totalNanos += BigInt(t.charged_nanos);
    });
    const metrics = document.createElement("div");
    metrics.className = "inline-metrics";
    [
      ["Turns", String(turns.length)],
      ["Input tok", String(totalIn)],
      ["Output tok", String(totalOut)],
      ["Total cost", allPriced ? formatNanos(totalNanos.toString()) : "unpriced"],
    ].forEach(([k, v]) => {
      const kv = document.createElement("div");
      kv.className = "metric-kv";
      const ke = document.createElement("span");
      ke.className = "metric-k";
      ke.textContent = k;
      const ve = document.createElement("span");
      ve.className = "metric-v";
      ve.textContent = v;
      kv.append(ke, ve);
      metrics.appendChild(kv);
    });
    uBox.appendChild(metrics);
    if (activeTurn) {
      const pre = document.createElement("pre");
      pre.className = "code-box";
      pre.textContent = JSON.stringify({
        turn_index: activeTurn.turn_index,
        execution_mode: activeTurn.execution_mode,
        provider: activeTurn.provider,
        model: activeTurn.model,
        routing_mode: activeTurn.routing_mode,
        input_tokens: activeTurn.input_tokens,
        output_tokens: activeTurn.output_tokens,
        cost_usd: activeTurn.cost_usd,
        elapsed_ms: activeTurn.elapsed_ms,
      }, null, 2);
      uBox.appendChild(pre);
    }

    // Session Memory
    const memMeta = document.createElement("div");
    memMeta.className = "mono small muted";
    memMeta.textContent = "state_session=" + detail.session.state_session_id + " · rev=" + detail.session_state_revision;
    const memPre = document.createElement("pre");
    memPre.className = "code-box";
    memPre.textContent = JSON.stringify(detail.session_state || {}, null, 2);
    mBox.append(memMeta, memPre);

    // Diagnosis
    if (!activeTurn || !activeTurn.diagnosis) {
      const e = document.createElement("div");
      e.className = "empty-inline";
      e.textContent = "Diagnosis updates automatically after each turn.";
      dBox.appendChild(e);
    } else {
      const diag = activeTurn.diagnosis;
      const head = document.createElement("div");
      head.className = "toolbar";
      head.append(statusIndicator(activeTurn.status), tagInline(diag.category, activeTurn.status === "failed" ? "err" : ""));
      const p = document.createElement("p");
      p.textContent = diag.summary;
      const ul = document.createElement("ul");
      ul.className = "diag-list";
      (diag.remediations || []).forEach((r) => {
        const li = document.createElement("li");
        li.textContent = r;
        ul.appendChild(li);
      });
      dBox.append(head, p, ul);
    }
  }

  function renderPlaygroundThread() {
    const thread = $("pg-thread");
    thread.replaceChildren();
    const detail = state.pgDetail;
    if (!detail) {
      $("pg-session-title").textContent = "Agent Playground";
      $("pg-session-meta").textContent = "Select or start a session to stream responses, inspect tool calls, and monitor measured tokens and costs.";
      $("pg-export-report-btn").disabled = true;
      const e = document.createElement("div");
      e.className = "empty-inline";
      e.textContent = "Select or create a session from the left rail.";
      thread.appendChild(e);
      renderPlaygroundInspector();
      return;
    }

    $("pg-session-title").textContent = detail.session.title;
    $("pg-session-meta").textContent = detail.agent.agent_id + " v" + detail.agent.version +
      " · default=" + detail.agent.spec.execution_mode + " · state=" + detail.session.state_session_id;
    $("pg-export-report-btn").disabled = false;

    const turns = detail.turns || [];
    if (!turns.length) {
      const e = document.createElement("div");
      e.className = "empty-inline";
      e.textContent = "Session ready. Send a message below to execute " + detail.agent.spec.name + ".";
      thread.appendChild(e);
      renderPlaygroundInspector();
      return;
    }

    turns.forEach((turn) => {
      const card = document.createElement("div");
      card.className = "pg-turn";
      card.dataset.turnId = turn.id;

      const uRow = document.createElement("div");
      uRow.className = "pg-turn-user";
      const uTxt = document.createElement("div");
      uTxt.className = "pg-msg-text";
      uTxt.textContent = "Turn #" + turn.turn_index + ": " + turn.user_message;
      const uTags = document.createElement("div");
      uTags.className = "toolbar";
      uTags.append(
        tagInline(turn.execution_mode === "offline_demo" ? "OFFLINE DEMO" : "MODEL GATEWAY", turn.execution_mode === "offline_demo" ? "warn" : "free"),
        statusIndicator(turn.status)
      );
      uRow.append(uTxt, uTags);

      const body = document.createElement("div");
      body.className = "pg-turn-body";
      const msg = document.createElement("div");
      msg.className = "pg-msg-text";
      msg.textContent = turn.assistant_message || (turn.status === "waiting_approval" ? "Paused at human approval gate." : (turn.error_code ? "Error: " + turn.error_code : "No text output."));
      body.appendChild(msg);

      if (turn.structured_output) {
        const pre = document.createElement("pre");
        pre.className = "code-box";
        pre.textContent = JSON.stringify(turn.structured_output, null, 2);
        body.appendChild(pre);
      }

      if (turn.tool_calls && turn.tool_calls.length) {
        const wrap = document.createElement("div");
        wrap.className = "table-wrap";
        const tbl = document.createElement("table");
        tbl.className = "data-table data-table-compact";
        const thead = document.createElement("thead");
        const hr = document.createElement("tr");
        ["Tool", "Effect", "State", "Digest", "Duration"].forEach((h) => {
          const th = document.createElement("th");
          th.textContent = h;
          hr.appendChild(th);
        });
        thead.appendChild(hr);
        tbl.appendChild(thead);
        const tbody = document.createElement("tbody");
        turn.tool_calls.forEach((tc) => {
          const tr = document.createElement("tr");
          const td1 = document.createElement("td");
          td1.className = "mono";
          td1.textContent = tc.tool;
          const td2 = document.createElement("td");
          td2.className = "mono muted";
          td2.textContent = tc.effect;
          const td3 = document.createElement("td");
          td3.appendChild(statusIndicator(tc.state));
          const td4 = document.createElement("td");
          td4.className = "mono muted";
          td4.textContent = tc.output_digest ? tc.output_digest.slice(0, 12) : (tc.error_code || "—");
          const td5 = document.createElement("td");
          td5.className = "mono muted";
          td5.textContent = (tc.duration_ms || 0) + " ms";
          tr.append(td1, td2, td3, td4, td5);
          tbody.appendChild(tr);
        });
        tbl.appendChild(tbody);
        wrap.appendChild(tbl);
        body.appendChild(wrap);
      }

      const meta = document.createElement("div");
      meta.className = "pg-turn-meta";
      const stats = document.createElement("span");
      stats.className = "mono small muted";
      const tok = (turn.input_tokens || 0) + (turn.output_tokens || 0);
      stats.textContent = (turn.provider || "—") + " · " + tok + " tok · " +
        (turn.cost_usd ? formatUsd(turn.cost_usd) : "unpriced") + " · " + (turn.elapsed_ms || 0) + " ms";
      const actions = document.createElement("div");
      actions.className = "toolbar";

      const inspectBtn = document.createElement("button");
      inspectBtn.className = "btn btn-xs";
      inspectBtn.type = "button";
      inspectBtn.textContent = "Inspect";
      inspectBtn.addEventListener("click", () => {
        state.pgSelectedTurnId = turn.id;
        renderPlaygroundInspector();
      });
      actions.appendChild(inspectBtn);

      if (turn.status === "waiting_approval") {
        const apprBtn = document.createElement("button");
        apprBtn.className = "btn btn-primary btn-xs";
        apprBtn.type = "button";
        apprBtn.textContent = "Approve";
        apprBtn.addEventListener("click", async () => {
          try {
            const res = await api("POST", "/api/v1/playground/turns/" + turn.id + "/approve", { decision: "approve", reason: "Approved in Playground" });
            state.pgSelectedTurnId = res.id;
            toast("Approved and resumed turn", "ok");
            await loadPlaygroundSession(detail.session.id);
          } catch (err) { toast(err.message, "err"); }
        });
        const denyBtn = document.createElement("button");
        denyBtn.className = "btn btn-danger btn-xs";
        denyBtn.type = "button";
        denyBtn.textContent = "Deny";
        denyBtn.addEventListener("click", async () => {
          try {
            const res = await api("POST", "/api/v1/playground/turns/" + turn.id + "/approve", { decision: "deny", reason: "Denied in Playground" });
            state.pgSelectedTurnId = res.id;
            toast("Denied pending turn", "ok");
            await loadPlaygroundSession(detail.session.id);
          } catch (err) { toast(err.message, "err"); }
        });
        actions.append(apprBtn, denyBtn);
      } else if (["succeeded", "failed", "cancelled"].includes(turn.status)) {
        const retryBtn = document.createElement("button");
        retryBtn.className = "btn btn-xs";
        retryBtn.type = "button";
        retryBtn.textContent = "Retry";
        retryBtn.addEventListener("click", async () => {
          try {
            setStatusInline("pg-live-status", "running", "Retrying…");
            const res = await api("POST", "/api/v1/playground/turns/" + turn.id + "/retry");
            state.pgSelectedTurnId = res.id;
            setStatusInline("pg-live-status", res.status, res.status);
            toast("Retry turn " + res.status, res.status === "succeeded" ? "ok" : "err");
            await loadPlaygroundSession(detail.session.id);
          } catch (err) {
            setStatusInline("pg-live-status", "err", "Error");
            toast(err.message, "err");
          }
        });
        actions.appendChild(retryBtn);
      }
      meta.append(stats, actions);
      card.append(uRow, body, meta);
      thread.appendChild(card);
    });
    thread.scrollTop = thread.scrollHeight;
    renderPlaygroundInspector();
  }

  async function loadPlaygroundSession(sessionId) {
    state.pgSessionId = sessionId;
    state.pgDetail = await api("GET", "/api/v1/playground/sessions/" + sessionId);
    if (state.pgDetail && state.pgDetail.session) {
      const idx = state.pgSessions.findIndex((s) => s.id === state.pgDetail.session.id);
      if (idx >= 0) state.pgSessions[idx] = state.pgDetail.session;
    }
    const turns = state.pgDetail.turns || [];
    if (!turns.some((t) => t.id === state.pgSelectedTurnId)) {
      state.pgSelectedTurnId = turns.length ? turns[turns.length - 1].id : null;
    }
    renderPlaygroundSessionsList();
    renderPlaygroundThread();
  }

  function renderPlaygroundSessionsList() {
    const list = $("pg-sessions-list");
    list.replaceChildren();
    if (!state.pgSessions.length) {
      const e = document.createElement("div");
      e.className = "empty-inline";
      e.textContent = "No sessions yet. Select an agent above and click New Session.";
      list.appendChild(e);
      return;
    }
    state.pgSessions.forEach((s) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "run-row" + (state.pgSessionId === s.id ? " selected" : "");
      const top = document.createElement("div");
      top.className = "run-row-top";
      const nm = document.createElement("span");
      nm.className = "run-row-wf";
      nm.textContent = s.title;
      top.append(nm, tagInline(s.turn_count + "t"));
      const sub = document.createElement("span");
      sub.className = "mono small muted";
      sub.textContent = s.agent_id + " · " + s.id.slice(0, 8);
      row.append(top, sub);
      row.addEventListener("click", () => loadPlaygroundSession(s.id).catch((err) => toast(err.message, "err")));
      list.appendChild(row);
    });
  }

  async function refreshPlayground() {
    const [agents, sessions] = await Promise.all([
      api("GET", "/api/v1/agents"),
      api("GET", "/api/v1/playground/sessions"),
    ]);
    state.agents = agents;
    state.pgSessions = sessions;
    const sel = $("pg-agent-select");
    const prev = sel.value || state.selectedAgentId || "";
    sel.replaceChildren();
    if (!agents.length) {
      const o = document.createElement("option");
      o.value = "";
      o.textContent = "No agents saved yet";
      sel.appendChild(o);
    } else {
      agents.forEach((a) => {
        const o = document.createElement("option");
        o.value = a.agent_id + "|" + a.revision;
        o.textContent = a.name + " (v" + a.version + " · " + a.execution_mode + ")";
        sel.appendChild(o);
      });
      const match = Array.from(sel.options).find((o) => o.value === prev || o.value.startsWith(prev + "|"));
      if (match) sel.value = match.value;
    }
    renderPlaygroundSessionsList();
    if (state.pgSessionId && sessions.some((s) => s.id === state.pgSessionId)) {
      await loadPlaygroundSession(state.pgSessionId);
    } else if (sessions.length) {
      await loadPlaygroundSession(sessions[0].id);
    } else {
      state.pgDetail = null;
      renderPlaygroundThread();
    }
  }

  async function sendPlaygroundMessageStream() {
    const message = $("pg-input").value.trim();
    if (!message) return;
    if (!state.pgSessionId) {
      const selVal = $("pg-agent-select").value;
      if (!selVal) return toast("Create an agent in Agent Studio first.", "err");
      const [aid, rev] = selVal.split("|");
      const created = await api("POST", "/api/v1/playground/sessions", { agent_id: aid, agent_revision: rev });
      state.pgSessionId = created.id;
      await refreshPlayground();
    }
    const payload = { message };
    const modeOv = $("pg-mode-override").value;
    if (modeOv) payload.execution_mode_override = modeOv;
    const memQ = $("pg-mem-query").value.trim();
    if (memQ) payload.memory_query = memQ;

    $("pg-input").value = "";
    $("pg-send-btn").disabled = true;
    $("pg-cancel-btn").disabled = false;
    setStatusInline("pg-live-status", "running", "Streaming…");

    const thread = $("pg-thread");
    const liveCard = document.createElement("div");
    liveCard.className = "pg-turn";
    const uRow = document.createElement("div");
    uRow.className = "pg-turn-user";
    const uTxt = document.createElement("div");
    uTxt.className = "pg-msg-text";
    uTxt.textContent = "Live turn: " + message;
    uRow.append(uTxt, statusIndicator("running"));
    const body = document.createElement("div");
    body.className = "pg-turn-body";
    const liveMsg = document.createElement("div");
    liveMsg.className = "pg-msg-text";
    liveMsg.textContent = "";
    body.appendChild(liveMsg);
    liveCard.append(uRow, body);
    thread.appendChild(liveCard);
    thread.scrollTop = thread.scrollHeight;

    const controller = new AbortController();
    state.pgAbort = controller;
    state.pgActiveTurnId = null;

    try {
      const resp = await fetch("/api/v1/playground/sessions/" + state.pgSessionId + "/turns/stream", {
        method: "POST",
        headers: { "Authorization": "Bearer " + state.token, "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        credentials: "omit",
        signal: controller.signal,
      });
      if (!resp.ok || !resp.body) {
        const errText = await resp.text();
        let errMsg = "HTTP " + resp.status;
        try {
          const parsed = JSON.parse(errText);
          if (parsed && parsed.title) errMsg = parsed.code + ": " + parsed.title;
        } catch (_) {}
        throw new Error(errMsg);
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let finalTurn = null;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() || "";
        for (const frame of parts) {
          const line = frame.trim();
          if (!line.startsWith("data: ")) continue;
          const ev = JSON.parse(line.slice(6));
          if (ev.turn_id) state.pgActiveTurnId = ev.turn_id;
          if (ev.type === "delta" && ev.text) {
            liveMsg.textContent += ev.text;
            thread.scrollTop = thread.scrollHeight;
          } else if (ev.type === "status" && ev.status) {
            setStatusInline("pg-live-status", ev.status, ev.detail || ev.status);
          } else if (ev.turn) {
            finalTurn = ev.turn;
            state.pgSelectedTurnId = ev.turn.id;
            setStatusInline("pg-live-status", ev.turn.status, ev.turn.status);
          }
        }
      }
      if (finalTurn && finalTurn.status === "failed") {
        toast("Turn failed: " + (finalTurn.error_code || "error"), "err");
      }
      await loadPlaygroundSession(state.pgSessionId);
    } catch (err) {
      if (err.name === "AbortError") {
        setStatusInline("pg-live-status", "cancelled", "Cancelled");
      } else {
        setStatusInline("pg-live-status", "err", "Failed");
        toast(err.message, "err");
      }
      if (state.pgSessionId) await loadPlaygroundSession(state.pgSessionId);
    } finally {
      state.pgAbort = null;
      state.pgActiveTurnId = null;
      $("pg-send-btn").disabled = false;
      $("pg-cancel-btn").disabled = true;
    }
  }

  // MULTI-AGENT TEAMS LOGIC
  const TEAM_ROLES_BY_PATTERN = {
    supervisor_specialist: ["supervisor", "specialist"],
    sequential: ["worker", "worker"],
    parallel: ["specialist", "specialist"],
    researcher_reviewer: ["researcher", "reviewer"],
    developer_tester: ["developer", "tester"],
    planner_executor: ["planner", "executor"],
  };
  const ALL_TEAM_ROLES = ["supervisor", "specialist", "researcher", "reviewer", "developer", "tester", "planner", "executor", "worker"];

  function renderTeamTopologySvg() {
    const svg = $("tm-topology-svg");
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    const members = state.teamDraftMembers;
    if (!members.length) return;
    const pattern = $("tm-pattern").value;
    addArrowMarker(svg, "tm-arrow", "var(--node-edge)");
    const w = 540;
    const h = 112;
    svg.setAttribute("viewBox", "0 0 " + w + " " + h);
    const count = members.length;
    const coords = members.map((m, i) => {
      if (pattern === "parallel") {
        return { x: 195, y: 10 + i * Math.max(28, Math.floor(88 / Math.max(1, count))) };
      }
      const stepX = count > 1 ? Math.min(165, Math.floor((w - 150) / (count - 1))) : 0;
      return { x: 14 + i * stepX, y: 34 };
    });

    for (let i = 0; i < members.length - 1; i++) {
      if (pattern === "parallel") break;
      const a = coords[i];
      const b = coords[i + 1];
      const line = document.createElementNS(SVG_NS, "line");
      line.setAttribute("x1", String(a.x + 122));
      line.setAttribute("y1", String(a.y + 20));
      line.setAttribute("x2", String(b.x));
      line.setAttribute("y2", String(b.y + 20));
      line.setAttribute("stroke", "var(--node-edge)");
      line.setAttribute("stroke-width", "1.4");
      line.setAttribute("marker-end", "url(#tm-arrow)");
      svg.appendChild(line);
    }

    members.forEach((m, i) => {
      const p = coords[i];
      const rect = document.createElementNS(SVG_NS, "rect");
      rect.setAttribute("x", String(p.x));
      rect.setAttribute("y", String(p.y));
      rect.setAttribute("width", "122");
      rect.setAttribute("height", "40");
      rect.setAttribute("rx", "4");
      rect.setAttribute("fill", "var(--node-bg)");
      rect.setAttribute("stroke", i === 0 ? "var(--accent)" : "var(--border-strong)");
      rect.setAttribute("stroke-width", "1.2");
      svg.appendChild(rect);
      const t1 = document.createElementNS(SVG_NS, "text");
      t1.setAttribute("x", String(p.x + 8));
      t1.setAttribute("y", String(p.y + 16));
      t1.setAttribute("fill", "var(--text)");
      t1.setAttribute("font-size", "10");
      t1.setAttribute("font-weight", "600");
      t1.setAttribute("font-family", "var(--font-mono)");
      t1.textContent = (m.member_id || "member").slice(0, 16);
      svg.appendChild(t1);
      const t2 = document.createElementNS(SVG_NS, "text");
      t2.setAttribute("x", String(p.x + 8));
      t2.setAttribute("y", String(p.y + 31));
      t2.setAttribute("fill", "var(--text-secondary)");
      t2.setAttribute("font-size", "9.5");
      t2.textContent = m.role;
      svg.appendChild(t2);
    });
  }

  function renderTeamMemberRows() {
    const box = $("tm-members-list");
    box.replaceChildren();
    state.teamDraftMembers.forEach((mem, idx) => {
      const row = document.createElement("div");
      row.className = "team-member-row";

      const idIn = document.createElement("input");
      idIn.type = "text";
      idIn.className = "mono";
      idIn.value = mem.member_id;
      idIn.setAttribute("aria-label", "Member ID " + (idx + 1));
      idIn.addEventListener("input", () => {
        mem.member_id = idIn.value.trim();
        renderTeamTopologySvg();
      });

      const agSel = document.createElement("select");
      agSel.setAttribute("aria-label", "Agent for member " + (idx + 1));
      if (!state.agents.length) {
        const o = document.createElement("option");
        o.value = mem.agent_id || "";
        o.textContent = mem.agent_id || "(save an agent first)";
        agSel.appendChild(o);
      } else {
        state.agents.forEach((a) => {
          const o = document.createElement("option");
          o.value = a.agent_id;
          o.textContent = a.name + " (" + a.agent_id + ")";
          if (a.agent_id === mem.agent_id) o.selected = true;
          agSel.appendChild(o);
        });
        if (!mem.agent_id && state.agents[0]) mem.agent_id = state.agents[0].agent_id;
      }
      agSel.addEventListener("change", () => { mem.agent_id = agSel.value; });

      const roleSel = document.createElement("select");
      roleSel.setAttribute("aria-label", "Role for member " + (idx + 1));
      ALL_TEAM_ROLES.forEach((r) => {
        const o = document.createElement("option");
        o.value = r;
        o.textContent = r;
        if (r === mem.role) o.selected = true;
        roleSel.appendChild(o);
      });
      roleSel.addEventListener("change", () => {
        mem.role = roleSel.value;
        renderTeamTopologySvg();
      });

      const delBtn = document.createElement("button");
      delBtn.className = "btn btn-danger btn-xs";
      delBtn.type = "button";
      delBtn.textContent = "Remove";
      delBtn.disabled = state.teamDraftMembers.length <= 2;
      delBtn.addEventListener("click", () => {
        state.teamDraftMembers.splice(idx, 1);
        renderTeamMemberRows();
        renderTeamTopologySvg();
      });

      row.append(idIn, agSel, roleSel, delBtn);
      box.appendChild(row);
    });
    renderTeamTopologySvg();
  }

  function renderTeamRunDetail(run) {
    const box = $("tm-run-detail");
    box.replaceChildren();
    if (!run) return;
    const head = document.createElement("div");
    head.className = "toolbar";
    head.append(
      statusIndicator(run.status),
      tagInline(run.execution_mode),
      tagInline(run.calls_used + "/" + run.budget_calls_limit + " calls"),
      tagInline(run.tokens_used + "/" + run.budget_tokens_limit + " tok")
    );
    if (run.status === "waiting_approval") {
      const ok = document.createElement("button");
      ok.className = "btn btn-primary btn-xs";
      ok.type = "button";
      ok.textContent = "Approve";
      ok.addEventListener("click", async () => {
        try {
          const updated = await api("POST", "/api/v1/team-runs/" + run.id + "/approve", { decision: "approve" });
          toast("Approved team run", "ok");
          await refreshTeams();
          renderTeamRunDetail(updated);
        } catch (err) { toast(err.message, "err"); }
      });
      const no = document.createElement("button");
      no.className = "btn btn-danger btn-xs";
      no.type = "button";
      no.textContent = "Deny";
      no.addEventListener("click", async () => {
        try {
          const updated = await api("POST", "/api/v1/team-runs/" + run.id + "/approve", { decision: "deny", reason: "Denied by reviewer" });
          toast("Denied team run", "ok");
          await refreshTeams();
          renderTeamRunDetail(updated);
        } catch (err) { toast(err.message, "err"); }
      });
      head.append(ok, no);
    } else if (run.status === "failed" || run.status === "cancelled") {
      const resBtn = document.createElement("button");
      resBtn.className = "btn btn-xs";
      resBtn.type = "button";
      resBtn.textContent = "Resume Checkpoint";
      resBtn.addEventListener("click", async () => {
        try {
          const updated = await api("POST", "/api/v1/team-runs/" + run.id + "/resume");
          toast("Resumed team run: " + updated.status, updated.status === "succeeded" ? "ok" : "err");
          await refreshTeams();
          renderTeamRunDetail(updated);
        } catch (err) { toast(err.message, "err"); }
      });
      head.appendChild(resBtn);
    }
    box.appendChild(head);

    if (run.handoffs && run.handoffs.length) {
      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      const tbl = document.createElement("table");
      tbl.className = "data-table data-table-compact";
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      ["#", "Handoff", "Role", "Depth", "Status", "Duration"].forEach((h) => {
        const th = document.createElement("th");
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      run.handoffs.forEach((h) => {
        const tr = document.createElement("tr");
        const cells = [
          String(h.seq),
          h.from_member + " -> " + h.to_member,
          h.role,
          String(h.depth),
          null,
          (h.elapsed_ms || 0) + " ms",
        ];
        cells.forEach((c, idx) => {
          const td = document.createElement("td");
          if (idx === 4) td.appendChild(statusIndicator(h.status));
          else {
            td.className = idx === 2 ? "muted" : "mono";
            td.textContent = c;
          }
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      wrap.appendChild(tbl);
      box.appendChild(wrap);
    }

    const pre = document.createElement("pre");
    pre.className = "code-box";
    pre.textContent = run.final_output || (run.error_code ? "Error: " + run.error_code : JSON.stringify(run.shared_context, null, 2));
    box.appendChild(pre);
  }

  async function refreshTeams() {
    const [agents, teams, runs] = await Promise.all([
      api("GET", "/api/v1/agents"),
      api("GET", "/api/v1/teams"),
      api("GET", "/api/v1/team-runs"),
    ]);
    state.agents = agents;
    state.teams = teams;
    state.teamRuns = runs;

    if (!state.teamDraftMembers.length) {
      const roles = TEAM_ROLES_BY_PATTERN[$("tm-pattern").value] || ["researcher", "reviewer"];
      state.teamDraftMembers = roles.map((r, idx) => ({
        member_id: r + "-" + (idx + 1),
        agent_id: (agents[idx] || agents[0] || {}).agent_id || "",
        role: r,
      }));
    }
    renderTeamMemberRows();

    const sList = $("tm-saved-list");
    const runSel = $("tm-run-select");
    const prevSel = runSel.value;
    sList.replaceChildren();
    runSel.replaceChildren();
    if (!teams.length) {
      const e = document.createElement("div");
      e.className = "empty-inline";
      e.textContent = "No teams saved yet. Add >=2 saved agents on the left and click Save Team.";
      sList.appendChild(e);
      const o = document.createElement("option");
      o.value = "";
      o.textContent = "No teams saved";
      runSel.appendChild(o);
    } else {
      teams.forEach((t) => {
        const o = document.createElement("option");
        o.value = t.team_id + "|" + t.revision;
        o.textContent = t.name + " (" + t.pattern + " · v" + t.version + ")";
        runSel.appendChild(o);

        const row = document.createElement("div");
        row.className = "ledger-row";
        const meta = document.createElement("div");
        meta.className = "ledger-meta";
        const tt = document.createElement("span");
        tt.className = "ledger-title";
        tt.textContent = t.name;
        const sb = document.createElement("span");
        sb.className = "ledger-sub mono";
        sb.textContent = t.team_id + " · " + t.pattern + " · " + t.member_count + " members · " + t.context_isolation;
        meta.append(tt, sb);
        row.append(meta, tagInline("v" + t.version));
        sList.appendChild(row);
      });
      if (prevSel && Array.from(runSel.options).some((o) => o.value === prevSel)) runSel.value = prevSel;
    }

    $("tm-runs-count").textContent = runs.length + " run(s)";
    const rList = $("tm-runs-list");
    rList.replaceChildren();
    if (!runs.length) {
      const e = document.createElement("div");
      e.className = "empty-inline";
      e.textContent = "No team runs yet.";
      rList.appendChild(e);
      $("tm-run-detail").replaceChildren();
      return;
    }
    runs.forEach((r) => {
      const row = document.createElement("div");
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const tt = document.createElement("span");
      tt.className = "ledger-title mono";
      tt.textContent = r.team_id + " (" + r.id.slice(0, 8) + ")";
      const sb = document.createElement("span");
      sb.className = "ledger-sub mono";
      sb.textContent = r.handoffs.length + " handoffs · " + r.calls_used + " calls · " + r.tokens_used + " tok";
      meta.append(tt, sb);
      const right = document.createElement("div");
      right.className = "toolbar";
      right.appendChild(statusIndicator(r.status));
      const viewBtn = document.createElement("button");
      viewBtn.className = "btn btn-xs";
      viewBtn.type = "button";
      viewBtn.textContent = "Inspect";
      viewBtn.addEventListener("click", () => {
        state.selectedTeamRunId = r.id;
        renderTeamRunDetail(r);
      });
      right.appendChild(viewBtn);
      row.append(meta, right);
      rList.appendChild(row);
    });
    const active = runs.find((r) => r.id === state.selectedTeamRunId) || runs[0];
    if (active) renderTeamRunDetail(active);
  }

  // AGENT TEMPLATES LOGIC
  function updateTemplateModeNotice() {
    const mode = $("tpl-exec-mode").value;
    const notice = $("tpl-mode-notice");
    notice.replaceChildren();
    const b = document.createElement("strong");
    const p = document.createElement("p");
    p.className = "muted";
    if (mode === "model_gateway") {
      b.textContent = "Authorized Local / Free Model Inference Mode";
      p.textContent = "Instantiated templates will bind to the selected configured route with allow_paid=false and real SQL ledger accounting.";
    } else {
      b.textContent = "Offline Demo Mode Active";
      p.textContent = "Templates run deterministically at $0.00 with zero LLM inference using real AgentOS tools, memory, approvals, and traces.";
    }
    notice.append(b, p);
  }

  async function refreshAgentTemplates() {
    const templates = await api("GET", "/api/v1/agent-templates");
    try {
      state.gatewayRoutes = await api("GET", "/api/v1/models/routes");
    } catch (_) {
      state.gatewayRoutes = [];
    }
    const rSel = $("tpl-route-select");
    const prev = rSel.value;
    rSel.replaceChildren();
    const noneOpt = document.createElement("option");
    noneOpt.value = "";
    noneOpt.textContent = "(no route — offline demo)";
    rSel.appendChild(noneOpt);
    state.gatewayRoutes.forEach((rt) => {
      const o = document.createElement("option");
      o.value = rt.name;
      o.textContent = rt.name + " (" + rt.classification + ")";
      rSel.appendChild(o);
    });
    if (prev && Array.from(rSel.options).some((o) => o.value === prev)) rSel.value = prev;

    $("tpl-count").textContent = String(templates.length);
    const tbody = $("tpl-table-body");
    tbody.replaceChildren();
    templates.forEach((tpl) => {
      const tr = document.createElement("tr");
      const tdName = document.createElement("td");
      const title = document.createElement("div");
      title.className = "ledger-title";
      title.textContent = tpl.name;
      const desc = document.createElement("div");
      desc.className = "ledger-sub";
      desc.textContent = tpl.description;
      tdName.append(title, desc);

      const tdKind = document.createElement("td");
      tdKind.appendChild(tagInline(tpl.kind === "team" ? "TEAM · 3 AGENTS" : "AGENT", tpl.kind === "team" ? "free" : ""));

      const tdCap = document.createElement("td");
      tdCap.className = "mono muted small";
      const parts = [];
      if (tpl.spec.tools && tpl.spec.tools.length) parts.push("tools:" + tpl.spec.tools.join(","));
      if (tpl.spec.memory && tpl.spec.memory.enabled) parts.push("memory");
      if (tpl.spec.structured_output) parts.push("json");
      if (tpl.spec.approval && tpl.spec.approval.require_approval) parts.push("approval");
      tdCap.textContent = parts.length ? parts.join(" · ") : "text";

      const tdSample = document.createElement("td");
      tdSample.className = "small muted";
      tdSample.textContent = tpl.sample_prompt;

      const tdAct = document.createElement("td");
      tdAct.className = "col-right";
      const bar = document.createElement("div");
      bar.className = "toolbar";

      const buildPayload = () => {
        const mode = $("tpl-exec-mode").value;
        const route = $("tpl-route-select").value || null;
        if (mode === "model_gateway" && !route) {
          throw new Error("Select a configured gateway route before instantiating in Model Gateway mode.");
        }
        return {
          execution_mode: mode,
          model_route: mode === "model_gateway" ? route : null,
          routing_mode: $("tpl-routing-mode").value,
        };
      };

      const custBtn = document.createElement("button");
      custBtn.className = "btn btn-xs";
      custBtn.type = "button";
      custBtn.textContent = "Customize";
      custBtn.addEventListener("click", async () => {
        try {
          const res = await api("POST", "/api/v1/agent-templates/" + tpl.id + "/instantiate", buildPayload());
          if (res.team_id) {
            await openTab("teams");
            toast("Instantiated team template " + res.team_id, "ok");
          } else {
            populateAgentForm(res.agent);
            await openTab("agents");
            await loadAgentRevisions(res.agent.agent_id);
            toast("Instantiated " + res.agent.spec.name + " in Agent Studio", "ok");
          }
        } catch (err) { toast(err.message, "err"); }
      });

      const runBtn = document.createElement("button");
      runBtn.className = "btn btn-primary btn-xs";
      runBtn.type = "button";
      runBtn.textContent = "Instantiate & Run";
      runBtn.addEventListener("click", async () => {
        runBtn.disabled = true;
        try {
          const res = await api("POST", "/api/v1/agent-templates/" + tpl.id + "/instantiate", buildPayload());
          if (res.team_id) {
            const run = await api("POST", "/api/v1/team-runs", {
              team_id: res.team_id,
              team_revision: res.team_revision,
              task: tpl.sample_prompt,
            }, { "Idempotency-Key": randomKey("tpl-team") });
            state.selectedTeamRunId = run.id;
            await openTab("teams");
            toast("Ran team template (" + run.handoffs.length + " handoffs)", "ok");
          } else {
            const sess = await api("POST", "/api/v1/playground/sessions", {
              agent_id: res.agent.agent_id,
              agent_revision: res.agent.revision,
              title: tpl.name + " (" + res.execution_mode + ")",
            });
            await api("POST", "/api/v1/playground/sessions/" + sess.id + "/turns", { message: tpl.sample_prompt });
            state.pgSessionId = sess.id;
            await openTab("playground");
            toast("Executed " + tpl.name + " (" + res.execution_mode + ")", "ok");
          }
        } catch (err) { toast(err.message, "err"); }
        finally { runBtn.disabled = false; }
      });

      bar.append(custBtn, runBtn);
      tdAct.appendChild(bar);
      tr.append(tdName, tdKind, tdCap, tdSample, tdAct);
      tbody.appendChild(tr);
    });
  }

  // MODEL ARENA LOGIC
  function parseExpectedTerms(raw) {
    const text = (raw || "").trim();
    if (!text) return null;
    const out = {};
    for (const part of text.split(",")) {
      const piece = part.trim();
      if (!piece) continue;
      const idx = piece.lastIndexOf(":");
      if (idx === -1) out[piece] = true;
      else out[piece.slice(0, idx).trim()] = piece.slice(idx + 1).trim().toLowerCase() !== "false";
    }
    return Object.keys(out).length ? out : null;
  }

  function renderArenaChart(results) {
    const box = $("ar-chart-box");
    box.replaceChildren();
    const measured = (results || []).filter((r) => r.status === "succeeded");
    if (!measured.length) {
      const e = document.createElement("div");
      e.className = "empty-inline";
      e.textContent = "No succeeded candidate measurements to chart yet.";
      box.appendChild(e);
      return;
    }
    const maxLat = Math.max(1, ...measured.map((r) => r.latency_ms || 0));
    const rowH = 26;
    const h = measured.length * rowH + 10;
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 460 " + h);
    svg.setAttribute("class", "chart-svg");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Measured model latency comparison chart");
    measured.forEach((r, idx) => {
      const y = 6 + idx * rowH;
      const lbl = document.createElementNS(SVG_NS, "text");
      lbl.setAttribute("x", "0");
      lbl.setAttribute("y", String(y + 12));
      lbl.setAttribute("fill", "var(--text-secondary)");
      lbl.setAttribute("font-size", "10.5");
      lbl.setAttribute("font-family", "var(--font-mono)");
      lbl.textContent = r.label.slice(0, 16);
      svg.appendChild(lbl);

      const bg = document.createElementNS(SVG_NS, "rect");
      bg.setAttribute("x", "124");
      bg.setAttribute("y", String(y + 3));
      bg.setAttribute("width", "218");
      bg.setAttribute("height", "12");
      bg.setAttribute("rx", "2");
      bg.setAttribute("fill", "var(--surface-subtle)");
      svg.appendChild(bg);

      const w = Math.max(4, Math.round(((r.latency_ms || 0) / maxLat) * 218));
      const bar = document.createElementNS(SVG_NS, "rect");
      bar.setAttribute("x", "124");
      bar.setAttribute("y", String(y + 3));
      bar.setAttribute("width", String(w));
      bar.setAttribute("height", "12");
      bar.setAttribute("rx", "2");
      bar.setAttribute("fill", r.is_free ? "var(--ok)" : "var(--accent)");
      svg.appendChild(bar);

      const val = document.createElementNS(SVG_NS, "text");
      val.setAttribute("x", "350");
      val.setAttribute("y", String(y + 12));
      val.setAttribute("fill", "var(--text)");
      val.setAttribute("font-size", "10");
      val.setAttribute("font-family", "var(--font-mono)");
      val.textContent = r.latency_ms + " ms · " + (r.total_tokens ?? 0) + " tok";
      svg.appendChild(val);
    });
    box.appendChild(svg);
  }

  function renderArenaDetail(run) {
    const tbody = $("ar-results-body");
    tbody.replaceChildren();
    if (!run || !(run.results || []).length) {
      renderArenaChart([]);
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 7;
      td.className = "empty-cell";
      td.textContent = "Run a comparison to measure latency, tokens, costs, and validity.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    renderArenaChart(run.results);
    run.results.forEach((r) => {
      const tr = document.createElement("tr");
      const td1 = document.createElement("td");
      td1.className = "mono";
      td1.textContent = r.label;
      const td2 = document.createElement("td");
      td2.appendChild(statusIndicator(r.status === "blocked" ? "denied" : r.status, r.error_code || r.status));
      const td3 = document.createElement("td");
      td3.className = "mono muted";
      td3.textContent = r.latency_ms + " ms";
      const td4 = document.createElement("td");
      td4.className = "mono";
      td4.textContent = r.total_tokens != null ? (r.total_tokens + " tok") : "—";
      const td5 = document.createElement("td");
      td5.className = "mono";
      td5.textContent = r.cost_usd ? formatUsd(r.cost_usd) : (r.is_free ? "$0.00" : "—");
      const td6 = document.createElement("td");
      td6.className = "mono muted";
      const checks = [];
      if (r.structured_valid !== null && r.structured_valid !== undefined) checks.push("json:" + (r.structured_valid ? "ok" : "fail"));
      if (r.tool_calls_valid !== null && r.tool_calls_valid !== undefined) checks.push("tools:" + (r.tool_calls_valid ? "ok" : "fail") + "(" + r.tool_calls_count + ")");
      td6.textContent = checks.length ? checks.join(" · ") : "—";
      const td7 = document.createElement("td");
      td7.className = "mono col-right";
      td7.textContent = r.eval_score != null ? String(r.eval_score) : "—";
      tr.append(td1, td2, td3, td4, td5, td6, td7);
      tbody.appendChild(tr);
    });
    $("ar-output-box").textContent = JSON.stringify(
      run.results.map((r) => ({
        label: r.label,
        provider: r.provider,
        model: r.model,
        status: r.status,
        error_code: r.error_code,
        output_text: r.output_text,
        structured_output: r.structured_output,
        tool_calls: r.tool_calls,
        eval_details: r.eval_details,
      })),
      null,
      2
    );
  }

  async function refreshArena() {
    const runs = await api("GET", "/api/v1/arena/runs");
    state.arenaRuns = runs;
    try {
      state.gatewayRoutes = await api("GET", "/api/v1/models/routes");
      $("ar-banner").textContent = "Model Gateway active (" + state.gatewayRoutes.length +
        " route(s)). Free & local candidates run immediately; paid models require explicit consent.";
      $("ar-run-btn").disabled = false;
    } catch (_) {
      state.gatewayRoutes = [];
      $("ar-banner").textContent = "Model Gateway disabled on this server. Restart with --enable-gateway and gateway.json to run Model Arena comparisons.";
      $("ar-run-btn").disabled = true;
    }

    const cBox = $("ar-candidates-box");
    cBox.replaceChildren();
    let count = 0;
    state.gatewayRoutes.forEach((rt) => {
      rt.candidates.forEach((cap) => {
        count++;
        const row = document.createElement("div");
        row.className = "ledger-row";
        const lbl = document.createElement("label");
        lbl.className = "check-inline";
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.dataset.arRoute = rt.name;
        cb.dataset.arProvider = cap.provider;
        cb.dataset.arFree = String(Boolean(cap.is_free));
        cb.dataset.arLocal = String(Boolean(cap.local));
        cb.checked = Boolean(cap.is_free);
        const txt = document.createElement("span");
        txt.className = "mono";
        txt.textContent = cap.provider + " (" + cap.model + ") · " + rt.name;
        lbl.append(cb, txt);
        row.append(lbl, tagInline(cap.is_free ? "FREE $0" : "PAID", cap.is_free ? "free" : "warn"));
        cBox.appendChild(row);
      });
    });
    if (!count) {
      const e = document.createElement("div");
      e.className = "empty-inline";
      e.textContent = "No gateway candidates available.";
      cBox.appendChild(e);
    }

    $("ar-runs-count").textContent = runs.length + " run(s)";
    const hBox = $("ar-history-list");
    hBox.replaceChildren();
    if (!runs.length) {
      const e = document.createElement("div");
      e.className = "empty-inline";
      e.textContent = "No saved Arena comparisons yet.";
      hBox.appendChild(e);
      renderArenaDetail(null);
      return;
    }
    runs.forEach((r) => {
      const row = document.createElement("div");
      row.className = "ledger-row";
      const meta = document.createElement("div");
      meta.className = "ledger-meta";
      const t = document.createElement("span");
      t.className = "ledger-title mono";
      t.textContent = r.name + " (" + r.id.slice(0, 8) + ")";
      const s = document.createElement("span");
      s.className = "ledger-sub mono";
      s.textContent = r.results.length + " candidate(s) · paid_auth=" + r.paid_authorized;
      meta.append(t, s);
      const btn = document.createElement("button");
      btn.className = "btn btn-xs";
      btn.type = "button";
      btn.textContent = "Inspect";
      btn.addEventListener("click", () => {
        state.selectedArenaId = r.id;
        renderArenaDetail(r);
      });
      row.append(meta, btn);
      hBox.appendChild(row);
    });
    const active = runs.find((r) => r.id === state.selectedArenaId) || runs[0];
    if (active) renderArenaDetail(active);
  }

  let currentTab = "overview";
  let loading = 0;
  const loaders = {
    overview: refreshOverview,
    agents: refreshAgentStudio,
    playground: refreshPlayground,
    teams: refreshTeams,
    templates: refreshAgentTemplates,
    editor: refreshWorkflows,
    runs: () => Promise.all([refreshRuns(), state.selectedRunId && inspectRun(state.selectedRunId)]),
    approvals: refreshApprovals,
    observability: () => Promise.all([refreshWorkflows(), refreshObservability()]),
    gateway: refreshGateway,
    arena: refreshArena,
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
    state.selectedRunNodeId = null;
    state.lastDiagnosis = null;
    $("replay-run-btn").disabled = $("cancel-run-btn").disabled = $("export-otlp-btn").disabled = $("flight-recorder-btn").disabled = true;
    $("selected-run-title").textContent = "Loading run…";
    $("run-dag-canvas").replaceChildren();
    $("selected-step-banner").classList.add("hidden");
    $("review-run-btn").classList.add("hidden");
    $("runs-status-filter").value = "";
    document.querySelector('[data-subtab="steps"]').click();
    return openTab("runs");
  }

  // Command palette actions
  function commandEntries() {
    const entries = [
      { label: "Go to Overview", group: "nav", run: () => openTab("overview") },
      { label: "Go to Visual Workflow Studio", group: "nav", run: () => openTab("editor") },
      { label: "Go to Agent Studio (No-Code Builder)", group: "nav", run: () => openTab("agents") },
      { label: "Go to Agent Playground (Streaming Chat)", group: "nav", run: () => openTab("playground") },
      { label: "Go to Multi-Agent Teams", group: "nav", run: () => openTab("teams") },
      { label: "Go to Agent Templates (8 Ready-to-Run)", group: "nav", run: () => openTab("templates") },
      { label: "Go to Runs & Execution Debugger", group: "nav", run: () => openTab("runs") },
      { label: "Go to Approvals & Artifacts", group: "nav", run: () => openTab("approvals") },
      { label: "Go to Free & Budget Model Gateway", group: "nav", run: () => openTab("gateway") },
      { label: "Go to Model Arena (Compare Models)", group: "nav", run: () => openTab("arena") },
      { label: "Go to Evaluations & Traces", group: "nav", run: () => openTab("observability") },
      { label: "Go to Schedules & Memory", group: "nav", run: () => openTab("schedules") },
      { label: "Go to Security & Sandbox", group: "nav", run: () => openTab("security") },
      { label: "Toggle Light / Dark Theme", group: "ui", run: () => toggleTheme() },
      { label: "Toggle Navigation Sidebar", group: "ui", run: () => toggleSidebar() },
      { label: "Refresh Active View", group: "ui", run: () => refreshActive() },
    ];
    if (state.connected) {
      entries.push({ label: "Run Zero-Credit Offline Demo", group: "action", run: () => runOfflineDemoNow() });
    }
    TEMPLATE_META.forEach((tpl) => {
      entries.push({
        label: "Load Template: " + tpl.name,
        group: "template",
        run: () => {
          $("wf-template").value = tpl.key;
          $("wf-id").value = tpl.id;
          loadTemplate(tpl.key);
          openTab("editor");
        },
      });
    });
    return entries;
  }

  function renderCmdResults() {
    const q = $("cmd-input").value.trim().toLowerCase();
    const matches = commandEntries().filter((e) => !q || e.label.toLowerCase().includes(q) || e.group.includes(q));
    state.cmdMatches = matches;
    state.cmdIndex = Math.min(state.cmdIndex, Math.max(0, matches.length - 1));
    const list = $("cmd-results");
    list.textContent = "";
    $("cmd-input").removeAttribute("aria-activedescendant");
    if (!matches.length) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.textContent = "No matching commands.";
      list.appendChild(empty);
      return;
    }
    matches.forEach((item, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.setAttribute("role", "option");
      btn.id = "cmd-option-" + idx;
      btn.tabIndex = -1;
      btn.setAttribute("aria-selected", String(idx === state.cmdIndex));
      if (idx === state.cmdIndex) $("cmd-input").setAttribute("aria-activedescendant", btn.id);
      btn.className = "cmd-item" + (idx === state.cmdIndex ? " active" : "");
      const lbl = document.createElement("span");
      lbl.textContent = item.label;
      const grp = document.createElement("span");
      grp.className = "cmd-item-group";
      grp.textContent = item.group;
      btn.append(lbl, grp);
      btn.addEventListener("click", () => {
        $("cmd-dialog").close();
        Promise.resolve(item.run()).catch((err) => toast(err.message, "err"));
      });
      list.appendChild(btn);
    });
    list.children[state.cmdIndex].scrollIntoView({ block: "nearest" });
  }

  function openCommandPalette() {
    const dlg = $("cmd-dialog");
    $("cmd-input").value = "";
    state.cmdIndex = 0;
    renderCmdResults();
    if (!dlg.open) dlg.showModal();
    $("cmd-input").setAttribute("aria-expanded", "true");
    $("cmd-input").focus();
  }

  $("cmd-dialog").addEventListener("close", () => $("cmd-input").setAttribute("aria-expanded", "false"));
  $("cmd-palette-btn").addEventListener("click", openCommandPalette);
  $("cmd-input").addEventListener("input", () => { state.cmdIndex = 0; renderCmdResults(); });
  $("cmd-input").addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      if (state.cmdMatches.length) state.cmdIndex = (state.cmdIndex + 1) % state.cmdMatches.length;
      renderCmdResults();
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      if (state.cmdMatches.length) state.cmdIndex = (state.cmdIndex - 1 + state.cmdMatches.length) % state.cmdMatches.length;
      renderCmdResults();
    } else if (ev.key === "Enter") {
      ev.preventDefault();
      const chosen = state.cmdMatches[state.cmdIndex];
      if (chosen) {
        $("cmd-dialog").close();
        Promise.resolve(chosen.run()).catch((err) => toast(err.message, "err"));
      }
    }
  });
  $("cmd-dialog").addEventListener("click", (ev) => {
    if (ev.target === $("cmd-dialog")) $("cmd-dialog").close();
  });

  document.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
      ev.preventDefault();
      openCommandPalette();
      return;
    }
    if (ev.key === "[" && !document.activeElement?.matches("input,textarea,select")) {
      toggleSidebar();
    }
  });

  $("sidebar-toggle").addEventListener("click", toggleSidebar);
  $("theme-toggle").addEventListener("click", toggleTheme);

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => openTab(btn.dataset.tab));
  });
  $("open-studio").addEventListener("click", () => openTab("editor"));
  $("review-run-btn").addEventListener("click", () => {
    $("approvals-filter").value = "pending";
    openTab("approvals");
  });

  const debuggerTabs = Array.from(document.querySelectorAll(".subtab"));
  function selectDebuggerTab(selected) {
    state.selectedSubtab = selected.dataset.subtab;
    debuggerTabs.forEach((btn) => {
      const active = btn === selected;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
      btn.tabIndex = active ? 0 : -1;
    });
    $("run-subpanel").setAttribute("aria-labelledby", selected.id);
  }
  debuggerTabs.forEach((btn, index) => {
    btn.id = "debug-" + btn.dataset.subtab;
    btn.setAttribute("aria-controls", "run-subpanel");
    btn.addEventListener("click", () => {
      selectDebuggerTab(btn);
      renderRunSubpanel();
    });
    btn.addEventListener("keydown", (ev) => {
      const count = debuggerTabs.length;
      const target = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: count - 1 }[ev.key];
      if (typeof target !== "number") return;
      ev.preventDefault();
      const tab = debuggerTabs[(target + count) % count];
      tab.focus();
      tab.click();
    });
  });
  selectDebuggerTab(debuggerTabs[0]);

  document.querySelectorAll(".itab").forEach((btn) => {
    btn.addEventListener("click", () => openInspectorTab(btn.dataset.itab));
  });

  function bindSegment(selector, onSelect) {
    const buttons = document.querySelectorAll(selector);
    buttons.forEach((btn) => {
      btn.setAttribute("aria-pressed", String(btn.classList.contains("active")));
      btn.addEventListener("click", () => {
        buttons.forEach((item) => {
          item.classList.toggle("active", item === btn);
          item.setAttribute("aria-pressed", String(item === btn));
        });
        onSelect(btn);
      });
    });
  }

  bindSegment("[data-studio-view]", (btn) => {
    const c = $("studio-center");
    c.classList.remove("view-canvas", "view-split", "view-json");
    c.classList.add("view-" + btn.dataset.studioView);
  });

  bindSegment("[data-gw-filter]", (btn) => {
    state.gatewayFilter = btn.dataset.gwFilter;
    renderGatewayCatalog();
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
      $("workspace-crumb").textContent = ws.id;
      setStatusInline("conn-status", "ok", "Connected");
      toast("Connected to workspace " + ws.id, "ok");
      $("token-input").classList.add("hidden");
      $("connect-guide").classList.add("hidden");
      $("connect-btn").textContent = "Disconnect";
      $("connect-btn").className = "btn btn-sm";
      await refreshActive();
    } catch (err) {
      state.token = "";
      state.connected = false;
      setStatusInline("conn-status", "err", "Auth failed");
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
        if (loading || document.hidden || document.activeElement?.matches("input,textarea,select")) return;
        if (currentTab === "approvals" && document.querySelector("#approvals-list input:not(:placeholder-shown)")) return;
        refreshActive();
      }, 5000);
    }
  });

  // Agent Studio actions
  $("ag-exec-mode").addEventListener("change", () => {
    $("ag-run-mode-pill").textContent = $("ag-exec-mode").value;
  });
  $("ag-route").addEventListener("change", () => {
    updateAgentProviderOptions($("ag-route").value, "");
  });
  $("ag-new-btn").addEventListener("click", () => {
    state.selectedAgentId = null;
    state.selectedAgentRevision = null;
    $("ag-id").value = "agent-" + Date.now().toString().slice(-4);
    $("ag-version-tag").textContent = "draft";
    $("ag-name").value = "New Agent";
    $("ag-role").value = "Specialist";
    $("ag-desc").value = "";
    $("ag-tags").value = "";
    $("ag-instructions").value = "Follow workspace policies, stay within budgets, and produce verifiable outputs.";
    $("ag-exec-mode").value = "offline_demo";
    $("ag-run-mode-pill").textContent = "offline_demo";
    $("ag-route").value = "";
    updateAgentProviderOptions("", "");
    $("ag-routing-mode").value = "free_only";
    $("ag-allow-paid").checked = false;
    $("ag-temp").value = "";
    $("ag-ctx").value = "";
    $("ag-max-out").value = "512";
    $("ag-mem-enabled").checked = false;
    $("ag-mem-autosave").checked = false;
    $("ag-mem-query").value = "";
    $("ag-require-approval").checked = false;
    $("ag-schema").value = "";
    $("ag-feedback").textContent = "New draft";
    renderAgentToolsChecklist([]);
  });
  $("ag-validate-btn").addEventListener("click", async () => {
    try {
      const aid = agentIdInput();
      const spec = collectAgentSpecFromForm();
      const res = await api("POST", "/api/v1/agents/" + aid + "/validate", spec);
      $("ag-feedback").textContent = "Valid " + res.revision.slice(0, 10);
      toast("Agent profile valid (" + res.revision.slice(0, 12) + ")", "ok");
    } catch (err) {
      $("ag-feedback").textContent = "Invalid";
      toast(err.message, "err");
    }
  });
  $("ag-save-btn").addEventListener("click", async () => {
    try {
      const aid = agentIdInput();
      const spec = collectAgentSpecFromForm();
      const rev = await api("POST", "/api/v1/agents/" + aid + "/revisions", spec);
      populateAgentForm(rev);
      $("ag-feedback").textContent = "Saved v" + rev.version;
      toast("Saved " + rev.agent_id + " v" + rev.version, "ok");
      await refreshAgentStudio();
      await loadAgentRevisions(rev.agent_id);
    } catch (err) {
      $("ag-feedback").textContent = "Save failed";
      toast(err.message, "err");
    }
  });
  $("ag-dup-btn").addEventListener("click", async () => {
    try {
      const src = state.selectedAgentId || agentIdInput();
      const copyId = (src.slice(0, 54) + "-copy-" + Date.now().toString().slice(-3)).toLowerCase();
      const dup = await api("POST", "/api/v1/agents/" + src + "/duplicate", { new_agent_id: copyId });
      populateAgentForm(dup);
      toast("Duplicated as " + dup.agent_id, "ok");
      await refreshAgentStudio();
      await loadAgentRevisions(dup.agent_id);
    } catch (err) { toast(err.message, "err"); }
  });
  $("ag-export-btn").addEventListener("click", async () => {
    try {
      if (!state.selectedAgentId || !state.selectedAgentRevision) throw new Error("Save or select an agent version first.");
      const bundle = await api("GET", "/api/v1/agents/" + state.selectedAgentId + "/revisions/" + state.selectedAgentRevision + "/export");
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = state.selectedAgentId + "-" + state.selectedAgentRevision.slice(0, 10) + ".agent.json";
      a.click();
      URL.revokeObjectURL(url);
      $("ag-run-output").textContent = JSON.stringify(bundle, null, 2);
      toast("Exported verified portable agent bundle", "ok");
    } catch (err) { toast(err.message, "err"); }
  });
  $("ag-import-btn").addEventListener("click", () => $("ag-import-file").click());
  $("ag-import-file").addEventListener("change", async (ev) => {
    const file = ev.target.files && ev.target.files[0];
    ev.target.value = "";
    if (!file) return;
    try {
      const bundle = JSON.parse(await file.text());
      const rev = await api("POST", "/api/v1/agents/import", bundle);
      populateAgentForm(rev);
      toast("Imported verified agent " + rev.agent_id + " v" + rev.version, "ok");
      await refreshAgentStudio();
      await loadAgentRevisions(rev.agent_id);
    } catch (err) { toast(err.message, "err"); }
  });
  $("ag-card-btn").addEventListener("click", async () => {
    try {
      if (!state.selectedAgentId || !state.selectedAgentRevision) throw new Error("Save or select an agent version first.");
      const card = await api("GET", "/api/v1/agents/" + state.selectedAgentId + "/revisions/" + state.selectedAgentRevision + "/agent-card");
      $("ag-run-status").textContent = "A2A Agent Card (protocol " + card.protocol_version + ", zero credentials)";
      $("ag-run-output").textContent = JSON.stringify(card, null, 2);
      toast("Generated A2A Agent Card", "ok");
    } catch (err) { toast(err.message, "err"); }
  });
  $("ag-wf-preview-btn").addEventListener("click", async () => {
    try {
      if (!state.selectedAgentId || !state.selectedAgentRevision) throw new Error("Save or select an agent version first.");
      const wf = await api("POST", "/api/v1/agents/" + state.selectedAgentId + "/revisions/" + state.selectedAgentRevision + "/workflow-preview");
      $("wf-id").value = state.selectedAgentId;
      state.positions = computeAutoLayout(wf);
      state.selectedNodeId = wf.nodes[0] ? wf.nodes[0].id : null;
      writeEditorSpec(wf);
      await openTab("editor");
      toast("Compiled agent to Workflow Studio preview", "ok");
    } catch (err) { toast(err.message, "err"); }
  });
  $("ag-run-now-btn").addEventListener("click", async () => {
    $("ag-run-now-btn").disabled = true;
    try {
      const aid = agentIdInput();
      const spec = collectAgentSpecFromForm();
      const rev = await api("POST", "/api/v1/agents/" + aid + "/revisions", spec);
      populateAgentForm(rev);
      const msg = $("ag-test-prompt").value.trim() || "Run verification check.";
      $("ag-run-status").textContent = "Running " + rev.agent_id + " (" + rev.spec.execution_mode + ")…";
      const turn = await api("POST", "/api/v1/agents/" + rev.agent_id + "/run?revision=" + rev.revision, { message: msg });
      const tokLabel = (turn.input_tokens != null || turn.output_tokens != null)
        ? ((turn.input_tokens || 0) + (turn.output_tokens || 0)) + " tok"
        : "0 tok";
      const costLabel = turn.cost_usd ? formatUsd(turn.cost_usd) : "unpriced";
      $("ag-run-status").textContent = turn.status + " · " + turn.execution_mode + " · " + tokLabel + " · " + costLabel + " · " + (turn.elapsed_ms || 0) + " ms";
      $("ag-run-output").textContent = JSON.stringify({
        status: turn.status,
        execution_mode: turn.execution_mode,
        provider: turn.provider,
        model: turn.model,
        assistant_message: turn.assistant_message,
        structured_output: turn.structured_output,
        tool_calls: turn.tool_calls,
        diagnosis: turn.diagnosis,
      }, null, 2);
      toast("Agent turn " + turn.status, turn.status === "succeeded" ? "ok" : "err");
      await refreshAgentStudio();
      await loadAgentRevisions(rev.agent_id);
    } catch (err) {
      $("ag-run-status").textContent = "Error: " + err.message;
      toast(err.message, "err");
    } finally {
      $("ag-run-now-btn").disabled = false;
    }
  });
  $("ag-open-pg-btn").addEventListener("click", async () => {
    try {
      const aid = state.selectedAgentId || agentIdInput();
      const rev = state.selectedAgentRevision;
      if (aid && rev) {
        const created = await api("POST", "/api/v1/playground/sessions", { agent_id: aid, agent_revision: rev });
        state.pgSessionId = created.id;
      }
      await openTab("playground");
    } catch (err) { toast(err.message, "err"); }
  });

  // Agent Playground actions
  document.querySelectorAll(".pg-itab").forEach((btn) => {
    btn.addEventListener("click", () => openPlaygroundInspector(btn.dataset.pgItab));
  });
  $("pg-new-session-btn").addEventListener("click", async () => {
    try {
      const selVal = $("pg-agent-select").value;
      if (!selVal) throw new Error("Save an agent in Agent Studio first.");
      const [aid, rev] = selVal.split("|");
      const created = await api("POST", "/api/v1/playground/sessions", { agent_id: aid, agent_revision: rev });
      state.pgSessionId = created.id;
      toast("Started new Playground session", "ok");
      await refreshPlayground();
    } catch (err) { toast(err.message, "err"); }
  });
  $("pg-send-btn").addEventListener("click", () => {
    sendPlaygroundMessageStream().catch((err) => toast(err.message, "err"));
  });
  $("pg-input").addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
      ev.preventDefault();
      $("pg-send-btn").click();
    }
  });
  $("pg-cancel-btn").addEventListener("click", async () => {
    const turnId = state.pgActiveTurnId;
    if (state.pgAbort) state.pgAbort.abort();
    if (turnId) {
      try {
        await api("POST", "/api/v1/playground/turns/" + turnId + "/cancel");
        toast("Turn cancelled", "ok");
      } catch (_) {}
    }
  });
  $("pg-export-report-btn").addEventListener("click", async () => {
    if (!state.pgSessionId) return;
    try {
      const report = await api("GET", "/api/v1/playground/sessions/" + state.pgSessionId + "/report");
      const blob = new Blob([JSON.stringify(report, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "playground-report-" + state.pgSessionId.slice(0, 10) + ".json";
      a.click();
      URL.revokeObjectURL(url);
      toast("Exported SHA-256 report (" + report.sha256.slice(0, 10) + ")", "ok");
    } catch (err) { toast(err.message, "err"); }
  });

  // Multi-Agent Teams actions
  $("tm-pattern").addEventListener("change", () => {
    const roles = TEAM_ROLES_BY_PATTERN[$("tm-pattern").value] || ["worker", "worker"];
    state.teamDraftMembers.forEach((m, i) => {
      if (roles[i]) m.role = roles[i];
    });
    renderTeamMemberRows();
  });
  $("tm-add-member-btn").addEventListener("click", () => {
    if (state.teamDraftMembers.length >= 8) return toast("Teams support up to 8 members.", "err");
    const defaultRole = $("tm-pattern").value === "supervisor_specialist" ? "specialist" : "worker";
    state.teamDraftMembers.push({
      member_id: defaultRole + "-" + (state.teamDraftMembers.length + 1),
      agent_id: (state.agents[0] && state.agents[0].agent_id) || "",
      role: defaultRole,
    });
    renderTeamMemberRows();
  });
  $("tm-save-btn").addEventListener("click", async () => {
    try {
      const tid = $("tm-id").value.trim();
      if (!/^[a-z0-9_-]{1,64}$/.test(tid)) throw new Error("Invalid team_id.");
      if (state.teamDraftMembers.length < 2) throw new Error("Add at least 2 team members.");
      const members = state.teamDraftMembers.map((m) => {
        if (!m.agent_id) throw new Error("Select a saved agent for every member.");
        return {
          member_id: m.member_id,
          agent_id: m.agent_id,
          role: m.role,
          can_delegate_to: [],
          context_keys_read: [],
          context_keys_write: $("tm-isolation").value === "shared_scoped" ? [m.member_id] : [],
          max_steps: 3,
        };
      });
      const spec = {
        schema_version: 1,
        name: $("tm-name").value.trim() || tid,
        description: "Multi-agent team (" + $("tm-pattern").value + ")",
        pattern: $("tm-pattern").value,
        members,
        context_isolation: $("tm-isolation").value,
        require_approval_on_final: $("tm-approval").checked,
        allow_paid: $("tm-allow-paid").checked,
        budget: {
          max_total_calls: Number($("tm-max-calls").value) || 8,
          max_total_tokens: Number($("tm-max-tokens").value) || 16384,
          max_total_cost_nanos: $("tm-allow-paid").checked ? 100000000 : 0,
          max_delegation_depth: Number($("tm-max-depth").value) || 3,
          max_handoffs: Number($("tm-max-handoffs").value) || 10,
          timeout_seconds: 120,
        },
      };
      const rev = await api("POST", "/api/v1/teams/" + tid + "/revisions", spec);
      $("tm-feedback").textContent = "Saved v" + rev.version;
      toast("Saved team " + rev.team_id + " v" + rev.version, "ok");
      await refreshTeams();
    } catch (err) {
      $("tm-feedback").textContent = "Error";
      toast(err.message, "err");
    }
  });
  $("tm-run-btn").addEventListener("click", async () => {
    $("tm-run-btn").disabled = true;
    try {
      const sel = $("tm-run-select").value;
      if (!sel) throw new Error("Save a team first.");
      const [tid, rev] = sel.split("|");
      const task = $("tm-task-input").value.trim();
      if (!task) throw new Error("Enter a task for the team.");
      const run = await api("POST", "/api/v1/team-runs", {
        team_id: tid,
        team_revision: rev,
        task,
      }, { "Idempotency-Key": randomKey("team") });
      state.selectedTeamRunId = run.id;
      toast("Team run " + run.status + " (" + run.handoffs.length + " handoffs)", run.status === "succeeded" ? "ok" : "err");
      await refreshTeams();
      renderTeamRunDetail(run);
    } catch (err) { toast(err.message, "err"); }
    finally { $("tm-run-btn").disabled = false; }
  });

  // Templates & Arena listeners
  $("tpl-exec-mode").addEventListener("change", updateTemplateModeNotice);
  $("ar-run-btn").addEventListener("click", async () => {
    $("ar-run-btn").disabled = true;
    try {
      const selected = Array.from(document.querySelectorAll("#ar-candidates-box input[type=checkbox]"))
        .filter((el) => el.checked)
        .slice(0, 6);
      if (!selected.length) throw new Error("Select at least one configured model candidate.");
      const authPaid = $("ar-auth-paid").checked;
      const testTools = $("ar-test-tools").checked;
      const schema = testTools ? null : parseStructuredFields($("ar-schema").value);
      const expectedTerms = parseExpectedTerms($("ar-terms").value);
      const maxCostRaw = $("ar-max-cost").value.trim();
      const body = {
        name: $("ar-name").value.trim() || "comparison",
        prompt: $("ar-prompt").value.trim(),
        max_output_tokens: Number($("ar-max-out").value) || 256,
        authorize_paid: authPaid,
        max_cost_nanos_per_candidate: maxCostRaw === "" ? null : Number(maxCostRaw),
        structured_output: schema,
        expected_terms: expectedTerms,
        tools: testTools ? [{
          name: "lookup_release_status",
          description: "Inspect release checklist status for a component",
          parameters: { fields: { component: "string" } },
        }] : [],
        candidates: selected.map((el) => {
          const dup = selected.filter((x) => x.dataset.arProvider === el.dataset.arProvider).length > 1;
          return {
            label: dup ? (el.dataset.arProvider + "@" + el.dataset.arRoute) : el.dataset.arProvider,
            route: el.dataset.arRoute,
            provider: el.dataset.arProvider,
            routing_mode: el.dataset.arLocal === "true" ? "local_only" : (el.dataset.arFree === "true" ? "free_only" : "configured"),
          };
        }),
      };
      const res = await api("POST", "/api/v1/arena/runs", body);
      state.selectedArenaId = res.id;
      toast("Arena comparison completed (" + res.results.length + " candidates)", "ok");
      await refreshArena();
      renderArenaDetail(res);
    } catch (err) { toast(err.message, "err"); }
    finally { $("ar-run-btn").disabled = false; }
  });

  // Visual Workflow Studio actions
  function loadTemplate(key) {
    const spec = JSON.parse(JSON.stringify(TEMPLATES[key] || TEMPLATES.release_review));
    state.positions = computeAutoLayout(spec);
    state.pan = { x: 0, y: 0 };
    state.zoom = 1;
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
      state.pan = { x: 0, y: 0 };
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
    openInspectorTab("node");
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
    state.pan = { x: 0, y: 0 };
    renderDag();
  });
  $("fit-view-btn").addEventListener("click", () => {
    state.pan = { x: 0, y: 0 };
    state.zoom = 1;
    renderDag();
  });
  $("zoom-in-btn").addEventListener("click", () => { state.zoom = Math.min(1.8, +(state.zoom + 0.15).toFixed(2)); renderDag(); });
  $("zoom-out-btn").addEventListener("click", () => { state.zoom = Math.max(0.55, +(state.zoom - 0.15).toFixed(2)); renderDag(); });
  $("zoom-reset-btn").addEventListener("click", () => { state.zoom = 1; state.pan = { x: 0, y: 0 }; renderDag(); });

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
      toast("Workflow valid: " + res.revision.slice(0, 16), "ok");
    } catch (err) {
      $("wf-feedback").textContent = "Invalid";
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
  $("runs-status-filter").addEventListener("change", refreshActive);
  $("replay-run-btn").addEventListener("click", async () => {
    if (!state.selectedRunId) return;
    try {
      state.lastReplay = await api("POST", "/api/v1/runs/" + state.selectedRunId + "/replay");
      selectDebuggerTab(document.querySelector('[data-subtab="replay"]'));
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
    const ok = await confirmAction("Cancel active run?", "Stop execution of run " + state.selectedRunId.slice(0, 12) + "?", "Cancel Run");
    if (!ok) return;
    try {
      await api("POST", "/api/v1/runs/" + state.selectedRunId + "/cancel");
      toast("Run cancelled", "ok");
      await Promise.all([refreshRuns(), inspectRun(state.selectedRunId)]);
    } catch (err) { toast(err.message, "err"); }
  });

  // Approvals & Artifacts
  $("approvals-filter").addEventListener("change", refreshActive);
  $("copy-artifact-btn").addEventListener("click", async () => {
    if (!state.selectedArtifact) return;
    try {
      await navigator.clipboard.writeText($("artifact-detail").textContent);
      toast("Copied artifact JSON", "ok");
    } catch (_) {
      toast("Clipboard unavailable. Select and copy the artifact JSON.", "err");
    }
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
      await refreshObservability();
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

  // Model Gateway actions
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
      const tbl = document.createElement("table");
      tbl.className = "data-table data-table-compact";
      const thead = document.createElement("thead");
      const hr = document.createElement("tr");
      ["Status", "Provider", "Model", "Reason", "Cost"].forEach((h, idx) => {
        const th = document.createElement("th");
        if (idx === 4) th.className = "col-right";
        th.textContent = h;
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      res.decisions.forEach((d) => {
        const tr = document.createElement("tr");
        const td1 = document.createElement("td");
        td1.appendChild(statusIndicator(d.status));
        const td2 = document.createElement("td");
        td2.className = "mono";
        td2.textContent = d.provider;
        const td3 = document.createElement("td");
        td3.className = "mono muted";
        td3.textContent = d.model;
        const td4 = document.createElement("td");
        td4.className = "mono";
        td4.textContent = d.reason;
        const td5 = document.createElement("td");
        td5.className = "mono muted col-right";
        td5.textContent = d.estimated_cost_nanos !== null ? d.estimated_cost_nanos + " n$" : "unpriced";
        tr.append(td1, td2, td3, td4, td5);
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      box.appendChild(tbl);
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
        const empty = document.createElement("div");
        empty.className = "empty-inline";
        empty.textContent = "No providers configured.";
        box.appendChild(empty);
        return;
      }
      items.forEach((item) => {
        const row = document.createElement("div");
        row.className = "ledger-row";
        const meta = document.createElement("div");
        meta.className = "ledger-meta";
        const t = document.createElement("span");
        t.className = "ledger-title mono";
        t.textContent = item.provider + " (" + item.family + ")";
        const s = document.createElement("span");
        s.className = "ledger-sub mono";
        s.textContent = item.local
          ? "model=" + item.configured_model + " · found=" + (item.discovered_models.length ? item.discovered_models.join(", ") : "none")
          : "Remote public provider skipped during loopback discovery";
        meta.append(t, s);
        row.append(meta, statusIndicator(item.status));
        box.appendChild(row);
      });
      toast("Loopback discovery completed (" + items.length + " providers)", "ok");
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
  let sessionRequest = 0;
  $("state-session-id").addEventListener("input", () => {
    sessionRequest++;
    state.lastSessionRev = 0;
    ["state-topic", "state-summary", "state-cursor"].forEach((id) => { $(id).value = ""; });
    $("state-output").textContent = "";
  });
  function sessionId() {
    const sid = $("state-session-id").value.trim();
    if (/^[a-z0-9_-]{1,64}$/.test(sid)) return sid;
    $("state-output").textContent = "Invalid session ID. Use 1–64 lowercase letters, digits, underscores or hyphens.";
    return null;
  }
  $("state-load-btn").addEventListener("click", async () => {
    const sid = sessionId();
    if (!sid) return;
    const generation = ++sessionRequest;
    try {
      const [cur, hist] = await Promise.all([
        api("GET", "/api/v1/state/" + sid),
        api("GET", "/api/v1/state/" + sid + "/history"),
      ]);
      if (generation !== sessionRequest) return;
      state.lastSessionRev = cur.revision;
      $("state-output").textContent = JSON.stringify({ current: cur, history: hist }, null, 2);
    } catch (err) {
      if (generation !== sessionRequest) return;
      state.lastSessionRev = 0;
      $("state-output").textContent = "Unable to load session. " + err.message;
    }
  });
  $("state-patch-btn").addEventListener("click", async () => {
    const sid = sessionId();
    if (!sid) return;
    const generation = ++sessionRequest;
    const changes = {};
    if ($("state-topic").value.trim()) changes.topic = $("state-topic").value.trim();
    if ($("state-summary").value.trim()) changes.summary = $("state-summary").value.trim();
    if ($("state-cursor").value.trim()) changes.cursor = $("state-cursor").value.trim();
    try {
      const next = await api("PATCH", "/api/v1/state/" + sid, {
        expected_revision: state.lastSessionRev,
        changes,
        merge_disjoint: state.lastSessionRev > 0,
      });
      if (generation !== sessionRequest) return;
      state.lastSessionRev = next.revision;
      $("state-output").textContent = JSON.stringify(next, null, 2);
      toast("Session updated to rev " + next.revision, "ok");
    } catch (err) {
      if (generation === sessionRequest) toast(err.message, "err");
    }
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

  // Refresh buttons & initialization
  document.querySelectorAll('[id^="refresh-"]').forEach((btn) => btn.addEventListener("click", refreshActive));
  window.addEventListener("unhandledrejection", (event) => {
    event.preventDefault();
    toast(event.reason?.message || "Request failed", "err");
  });

  try {
    const savedTheme = localStorage.getItem("agentos_theme");
    if (savedTheme === "light" || savedTheme === "dark") applyTheme(savedTheme);
    if (localStorage.getItem("agentos_sidebar") === "collapsed") {
      $("app-shell").classList.add("collapsed");
      $("sidebar-toggle").setAttribute("aria-expanded", "false");
    }
  } catch (_) {}

  $("replay-run-btn").disabled = $("export-otlp-btn").disabled = $("flight-recorder-btn").disabled = $("cancel-run-btn").disabled = true;
  renderStudioTemplatesList();
  loadTemplate("release_review");
  checkHealth();
})();
