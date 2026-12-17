const { test, expect } = require("@playwright/test");
const { execFileSync, spawn } = require("node:child_process");
const { once } = require("node:events");
const http = require("node:http");
const { createInterface } = require("node:readline");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");

const root = path.resolve(__dirname, "../..");
const cli = path.join(root, ".venv", process.platform === "win32" ? "Scripts/agentos.exe" : "bin/agentos");
const output = path.join(root, "output/playwright");

function startingPort(server) {
  return new Promise((resolve, reject) => {
    const lines = createInterface({ input: server.stderr });
    lines.on("line", (line) => {
      if (line.includes('"server_starting"')) resolve(JSON.parse(line).port);
    });
    server.on("error", reject);
    server.once("exit", () => reject(new Error("AgentOS stopped during startup")));
  });
}

test("connect, publish, replay, fork, approve, themes and multi-viewport responsive layout", async ({ page, browser }) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "agentos-browser-"));
  const profile = path.join(dir, "profile");
  const args = ["--data-dir", profile];
  let app;
  try {
    fs.mkdirSync(output, { recursive: true });
    execFileSync(cli, ["init", ...args], { windowsHide: true });
    app = spawn(cli, ["serve", ...args, "--enable-ui", "--enable-artifacts", "--port", "0"], { windowsHide: true });
    const base = "http://127.0.0.1:" + await startingPort(app);
    await expect.poll(async () => {
      try { return (await fetch(base + "/health/ready")).ok; } catch { return false; }
    }).toBe(true);

    const requests = [], errors = [];
    page.on("pageerror", err => errors.push(err.name + ": " + err.message));
    page.on("request", req => {
      const url = new URL(req.url());
      if (url.origin !== base) errors.push("External request: " + req.url());
      requests.push(url.pathname);
    });
    const byId = id => page.locator("#" + id);
    const tab = name => page.locator('[data-tab="' + name + '"]').click();
    const capture = async name => {
      await expect(page.locator(".toast")).toHaveCount(0);
      await page.screenshot({ path: path.join(output, name + ".png") });
    };

    await page.goto(base + "/ui");
    await expect(byId("health-pill")).toHaveText("API Ready");
    const disconnected = requests.length;
    await byId("runs-status-filter").dispatchEvent("change");
    await byId("approvals-filter").dispatchEvent("change");
    expect(requests.slice(disconnected)).toEqual([]);
    await byId("token-input").fill("invalid");
    await byId("token-input").press("Enter");
    await expect(byId("conn-status")).toHaveText("Auth failed");
    await expect(byId("token-input")).toHaveValue("");

    const start = requests.length;
    const token = fs.readFileSync(path.join(profile, "local.token"), "utf8").trim();
    await byId("token-input").fill(token);
    await byId("connect-btn").click();
    await expect(byId("overview-runs-list")).toHaveText("No runs yet.");
    await expect(byId("quick-offline-demo")).toBeVisible();
    expect(requests.slice(start).sort()).toEqual([
      "/api/v1/metrics", "/api/v1/runs", "/api/v1/tools", "/api/v1/workspaces/local",
    ]);
    console.log("Chrome", browser.version(), "initial requests excluding deliberate failed sign-in", requests.length - 1);
    expect(await page.evaluate(secret => {
      return [document.body.outerHTML, JSON.stringify(localStorage), JSON.stringify(sessionStorage),
        document.querySelector("#token-input").value].some(value => value.includes(secret));
    }, token)).toBe(false);

    // Collapsible sidebar & Command Palette (Ctrl+K)
    await byId("sidebar-toggle").click();
    await expect(byId("sidebar-toggle")).toHaveAttribute("aria-expanded", "false");
    await byId("sidebar-toggle").click();
    await expect(byId("sidebar-toggle")).toHaveAttribute("aria-expanded", "true");

    await page.keyboard.press("Control+k");
    await expect(byId("cmd-dialog")).toBeVisible();
    await byId("cmd-input").press("ArrowDown");
    await expect(byId("cmd-input")).toHaveAttribute("aria-activedescendant", "cmd-option-1");
    await expect(byId("cmd-option-1")).toHaveAttribute("aria-selected", "true");
    await byId("cmd-input").fill("studio");
    await byId("cmd-input").press("Enter");
    await expect(byId("tab-editor")).toBeVisible();

    // Visual Workflow Studio validation, node editing, view modes & zoom
    await byId("wf-json").fill('{"nodes":[null]}');
    await expect(byId("wf-feedback")).toContainText("16 nodes");
    await expect(byId("add-agent-btn")).toBeDisabled();
    await byId("wf-json").fill("{");
    await expect(byId("wf-feedback")).toHaveText("JSON Error");
    await byId("load-template-btn").click();
    await page.locator('[data-studio-view="canvas"]').click();
    await expect(byId("studio-center")).toHaveClass(/view-canvas/);
    await page.locator('[data-studio-view="split"]').click();
    await expect(byId("studio-center")).toHaveClass(/view-split/);
    await expect(page.locator('[data-studio-view="split"]')).toHaveAttribute("aria-pressed", "true");
    await page.getByRole("button", { name: "Edit review", exact: true }).click();
    const outputNode = page.getByRole("radio", { name: "Workflow output node" });
    await expect(outputNode).toBeChecked();
    await outputNode.click();
    await expect(outputNode).toBeChecked();

    const node = page.getByRole("button", { name: "Edit user-checklist" });
    await byId("wf-id").fill("../bad");
    await byId("validate-wf-btn").click();
    await expect(byId("wf-feedback")).toHaveText("Invalid");
    await byId("wf-id").fill("release-review");
    await node.press("Enter");
    await expect(node).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByLabel("Node ID", { exact: true })).toHaveValue("user-checklist");
    await byId("zoom-in-btn").click();
    await expect(byId("canvas-coords")).toHaveText("115%");
    await byId("zoom-reset-btn").click();
    await expect(byId("canvas-coords")).toHaveText("100%");
    await byId("validate-wf-btn").click();
    await expect(byId("wf-feedback")).toHaveText(/^Valid /);
    await byId("publish-wf-btn").click();

    // Execution Debugger & synchronized DAG selection
    await expect(byId("selected-run-title")).toContainText("succeeded");
    await expect(page.locator(".attempt")).toHaveCount(3);
    await expect(byId("run-subpanel")).toContainText("fence");
    const miniNode = page.locator("#run-dag-canvas [role='button']").first();
    await miniNode.click();
    await expect(byId("selected-step-banner")).toBeVisible();
    await expect(page.locator("tr.attempt.row-highlighted")).toHaveCount(1);
    await page.getByRole("button", { name: "Clear node filter" }).click();
    await expect(byId("selected-step-banner")).toBeHidden();

    // Offline Replay & accessible <dialog> confirmation on Fork Run
    await byId("replay-run-btn").click();
    await expect(page.locator("#run-subpanel .status-inline").first()).toHaveText("match");
    await expect(page.locator(".diff-table tbody tr")).toHaveCount(3);
    await page.locator('[data-subtab="checkpoints"]').click();
    const fork = page.getByRole("button", { name: "Fork Run" }).first();
    await fork.click();
    await expect(byId("confirm-dialog")).toBeVisible();
    await byId("confirm-cancel-btn").click();
    await expect(byId("confirm-dialog")).toBeHidden();
    await expect(byId("runs-count")).toHaveText("1");
    await fork.click();
    await expect(byId("confirm-dialog")).toBeVisible();
    await byId("confirm-ok-btn").click();
    await expect(byId("runs-count")).toHaveText("2");
    await expect(byId("selected-run-title")).toContainText("succeeded");

    // Approval-gated publish workflow + Studio screenshot
    await tab("editor");
    await byId("wf-template").selectOption("approval_publish");
    await byId("load-template-btn").click();
    await byId("wf-id").fill("publish-report");
    await byId("validate-wf-btn").click();
    await expect(byId("wf-feedback")).toHaveText(/^Valid /);
    await capture("studio");
    await byId("publish-wf-btn").click();
    await expect(byId("selected-run-title")).toContainText("waiting_approval");
    await byId("review-run-btn").click();
    await expect(page.getByRole("button", { name: "Approve", exact: true })).toBeVisible();
    await capture("approvals");
    await page.getByRole("button", { name: "Approve", exact: true }).click();
    await expect.poll(async () => {
      await byId("refresh-approvals").click();
      return page.locator("#artifacts-list button").count();
    }).toBe(1);
    await page.locator("#artifacts-list button").click();
    await expect(byId("artifact-detail")).toContainText('"sha256"');
    await page.evaluate(() => {
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
        writeText: async (text) => { window.copiedArtifact = text; },
      } });
    });
    await byId("copy-artifact-btn").click();
    expect(await page.evaluate(() => window.copiedArtifact)).toEqual(await byId("artifact-detail").textContent());
    await page.evaluate(() => {
      navigator.clipboard.writeText = async () => { throw new Error("denied"); };
    });
    await byId("copy-artifact-btn").click();
    await expect(page.locator(".toast").filter({ hasText: "Clipboard unavailable" })).toBeVisible();
    await tab("runs");
    await expect(byId("selected-run-title")).toContainText("succeeded");
    await capture("attempts");
    await page.locator('[data-subtab="waterfall"]').click();
    await expect(page.locator(".waterfall-row").first()).toBeVisible();
    expect(await page.locator(".waterfall-track rect").evaluateAll(rects =>
      rects.length > 0 && rects.every(r => Number(r.getAttribute("width")) > 0))).toBe(true);
    await capture("waterfall");

    // Deny flow -> Failure Diagnosis screenshot
    await tab("editor");
    await byId("publish-wf-btn").click();
    await expect(byId("selected-run-title")).toContainText("waiting_approval");
    await byId("review-run-btn").click();
    await page.getByRole("button", { name: "Deny", exact: true }).click();
    await expect(page.getByRole("button", { name: "Deny", exact: true })).toHaveCount(0);
    await expect(page.locator("#artifacts-list button")).toHaveCount(1);
    await tab("runs");
    await expect(byId("selected-run-title")).toContainText("failed");
    // A late diagnosis error must not replace the currently selected debugger tab.
    let releaseDiagnosis;
    const paused = new Promise(resolve => { releaseDiagnosis = resolve; });
    await page.route("**/diagnosis", async route => {
      await paused;
      await route.fulfill({ status: 503, json: {} });
    }, { times: 1 });
    const pending = page.waitForRequest("**/diagnosis");
    await page.locator('[data-subtab="diagnosis"]').click();
    await pending;
    await page.keyboard.press("ArrowRight");
    await expect(byId("run-subpanel")).toHaveAttribute("aria-labelledby", "debug-waterfall");
    const settled = page.waitForResponse("**/diagnosis");
    releaseDiagnosis();
    await settled;
    await expect(page.locator(".waterfall-row").first()).toBeVisible();
    await page.locator('[data-subtab="diagnosis"]').click();
    await expect(byId("run-subpanel")).toContainText("approval_denied");
    await expect(byId("run-subpanel")).toContainText("Fork Safe Checkpoint");
    await capture("diagnosis");

    // Overview Dark + Command Palette + Light Theme captures
    await tab("overview");
    await expect(byId("overview-runs-count")).toHaveText("4");
    await expect(byId("outcomes")).toContainText("failed");
    await capture("dashboard");

    await page.keyboard.press("Control+k");
    await expect(byId("cmd-dialog")).toBeVisible();
    await capture("cmd-palette");
    await page.keyboard.press("Escape");
    await expect(byId("cmd-dialog")).toBeHidden();

    await byId("theme-toggle").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await capture("dashboard-light");
    await tab("editor");
    await capture("studio-light");
    await byId("theme-toggle").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");

    await tab("overview");
    await page.locator("#overview-runs-list button").first().click();
    await expect(byId("selected-run-title")).toContainText("failed");

    // Audit secondary views (Observability, Schedules & Memory, Security & Sandbox)
    await tab("observability");
    await expect(byId("traces-list")).toContainText("tool:publish_report");
    await capture("observability");
    await tab("schedules");
    await expect(byId("mem-index-pill")).not.toHaveText("Qdrant: unknown");
    await capture("schedules");
    const session = byId("state-session-id");
    await session.fill("../metrics");
    const beforeBadId = requests.length;
    await byId("state-load-btn").click();
    await expect(byId("state-output")).toContainText("Invalid session ID");
    expect(requests.slice(beforeBadId)).toEqual([]);
    for (const id of ["alpha", "beta"]) {
      await session.fill(id);
      await expect(byId("state-topic")).toHaveValue("");
      await byId("state-topic").fill("release");
      await byId("state-patch-btn").click();
      await expect(byId("state-output")).toContainText('"revision": 1');
      await expect(byId("state-output")).toContainText('"session_id": "' + id + '"');
    }
    await tab("security");
    await expect(byId("sandbox-summary")).toContainText("10 s");
    await byId("sb-check-btn").click();
    await expect(byId("sb-check-out")).toContainText("allowed");
    await capture("security");

    // Templates validation & memory replay
    await tab("editor");
    for (const template of ["conditional_branch", "multi_agent_triage", "memory_review"]) {
      await byId("wf-template").selectOption(template);
      await byId("load-template-btn").click();
      await byId("validate-wf-btn").click();
      await expect(byId("wf-feedback")).toHaveText(/^Valid /);
    }
    await byId("wf-id").fill("memory-review");
    await byId("publish-wf-btn").click();
    await expect(byId("selected-run-title")).toContainText("succeeded");
    await byId("replay-run-btn").click();
    await expect(page.locator("#run-subpanel .status-inline").first()).toHaveText("incomplete");
    await expect(byId("run-subpanel")).toContainText("uncaptured_memory");

    // Multi-viewport layout verification: Laptop (1280), Tablet (768), Mobile (390)
    const allTabs = [
      "agents", "playground", "teams", "templates", "editor",
      "runs", "approvals", "observability", "gateway", "arena", "schedules", "security", "overview",
    ];
    for (const vp of [
      { name: "laptop", width: 1280, height: 800, shot: false },
      { name: "tablet", width: 768, height: 1024, shot: true },
      { name: "mobile", width: 390, height: 820, shot: true },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      for (const t of allTabs) {
        await tab(t);
        await expect(byId("tab-" + t)).toBeVisible();
        await expect(byId("tab-" + t)).not.toHaveAttribute("aria-busy", "true");
        const sw = await page.evaluate(() => document.body.scrollWidth);
        expect(sw, `${vp.name}:${t}`).toBeLessThanOrEqual(vp.width);
      }
      if (vp.shot) await capture(vp.name);
    }

    await byId("connect-btn").click();
    await expect(byId("conn-status")).toHaveText("Disconnected");
    await expect(byId("token-input")).toHaveValue("");
    expect(errors).toEqual([]);
  } finally {
    if (app && app.exitCode == null && app.pid) {
      const closed = once(app, "close");
      app.kill();
      await closed;
    }
    fs.rmSync(dir, { recursive: true, maxRetries: 30, retryDelay: 100 });
  }
});

test("free and budget model gateway catalog, chart, discovery, explain and token preflight", async ({ page }) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "agentos-browser-gw-"));
  const profile = path.join(dir, "profile");
  const args = ["--data-dir", profile];
  let app;
  const mockBackend = http.createServer((req, res) => {
    if (req.url === "/health") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end('{"status":"ok"}');
    } else if (req.url === "/v1/models") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ object: "list", data: [{ id: "qwen2.5-local-gguf" }] }));
    } else if (req.url === "/api/tags") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ models: [{ name: "llama3.2:latest" }] }));
    } else if (req.url === "/v1/chat/completions" && req.method === "POST") {
      let body = "";
      req.on("data", chunk => { body += chunk; });
      req.on("end", () => {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({
          id: "chatcmpl-local-1",
          model: "qwen2.5-local-gguf",
          choices: [{ index: 0, message: { role: "assistant", content: "Migration and rollback checklist verified locally." }, finish_reason: "stop" }],
          usage: { prompt_tokens: 42, completion_tokens: 18, total_tokens: 60 },
        }));
      });
    } else if (req.url === "/api/chat" && req.method === "POST") {
      let body = "";
      req.on("data", chunk => { body += chunk; });
      req.on("end", () => {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({
          model: "llama3.2",
          message: { role: "assistant", content: "Ollama local verification succeeded." },
          prompt_eval_count: 35,
          eval_count: 15,
        }));
      });
    } else {
      res.writeHead(404);
      res.end();
    }
  });
  await new Promise(resolve => mockBackend.listen(0, "127.0.0.1", resolve));
  const bport = mockBackend.address().port;
  try {
    fs.mkdirSync(output, { recursive: true });
    execFileSync(cli, ["init", ...args], { windowsHide: true });
    const gwPath = path.join(profile, "gateway.json");
    fs.writeFileSync(gwPath, JSON.stringify({
      providers: {
        ollama_local: {
          family: "ollama",
          model: "llama3.2",
          endpoint: `http://127.0.0.1:${bport}/api/chat`,
          context_tokens: 8192,
          tier: "local",
          quality_tier: "standard",
          structured: true,
          price: { version: "local-zero", input_nanos: 0, output_nanos: 0 },
        },
        llama_cpp_local: {
          family: "llama_cpp",
          model: "qwen2.5-local-gguf",
          endpoint: `http://127.0.0.1:${bport}/v1/chat/completions`,
          context_tokens: 8192,
          tier: "local",
          quality_tier: "high",
          tools: true,
          structured: true,
          price: { version: "local-zero", input_nanos: 0, output_nanos: 0 },
        },
        unpriced_test: {
          family: "compatible",
          model: "unpriced-local",
          endpoint: `http://127.0.0.1:${bport}/v1/chat/completions`,
          context_tokens: 4096,
          tier: "local",
          price: null,
        },
        paid_cloud: {
          family: "openai",
          model: "gpt-4.1",
          secret_env: "AGENTOS_KEY_PAID_NEVER_USED",
          context_tokens: 32768,
          tier: "premium",
          quality_tier: "high",
          tools: true,
          price: { version: "paid", input_nanos: 5000, output_nanos: 15000 },
        },
      },
      routes: {
        "free-review": {
          classification: "public",
          default_mode: "free_only",
          candidates: ["unpriced_test", "paid_cloud", "ollama_local", "llama_cpp_local"],
        },
      },
      max_calls: 50,
      max_tokens: 200000,
      max_cost_nanos: 0,
    }), { mode: 0o600 });
    if (process.platform !== "win32") fs.chmodSync(gwPath, 0o600);

    app = spawn(cli, ["serve", ...args, "--enable-ui", "--enable-gateway", "--port", "0"], { windowsHide: true });
    const base = "http://127.0.0.1:" + await startingPort(app);
    await expect.poll(async () => {
      try { return (await fetch(base + "/health/ready")).ok; } catch { return false; }
    }).toBe(true);

    // Execute two genuine loopback gateway calls so the SQL ledger and usage bar chart reflect real telemetry
    const token = fs.readFileSync(path.join(profile, "local.token"), "utf8").trim();
    const genResp = await fetch(base + "/api/v1/models/generate", {
      method: "POST",
      headers: { "Authorization": "Bearer " + token, "Content-Type": "application/json" },
      body: JSON.stringify({
        route: "free-review",
        classification: "public",
        routing_mode: "free_only",
        prompt: "Verify migration and rollback checklist.",
        max_output_tokens: 128,
      }),
    });
    expect(genResp.status).toBe(200);

    const errors = [];
    page.on("pageerror", err => errors.push(err.name + ": " + err.message));
    page.on("request", req => {
      const url = new URL(req.url());
      if (url.origin !== base) errors.push("External request: " + req.url());
    });

    const byId = id => page.locator("#" + id);
    await page.goto(base + "/ui");
    await byId("token-input").fill(token);
    await byId("connect-btn").click();
    await expect(byId("quick-offline-demo")).toBeVisible();

    await page.locator('[data-tab="gateway"]').click();
    await expect(byId("gateway-state-banner")).toContainText("Model Gateway active");
    await expect(byId("gw-presets-list")).toContainText("llama.cpp Server");

    // Verify real SQL ledger SVG usage bar chart rendered from the loopback call
    await expect(byId("gw-usage-chart").locator("svg.chart-svg")).toBeVisible();
    await expect(byId("gw-usage-chart")).toContainText("llama_cpp_local");
    await expect(byId("gw-usage-chart")).toContainText("60 tok");

    // Verify capability filter buttons on Model Catalog
    await expect(byId("gateway-catalog-body").locator("tr")).toHaveCount(4);
    await page.locator('[data-gw-filter="free"]').click();
    await expect(page.locator('[data-gw-filter="free"]')).toHaveAttribute("aria-pressed", "true");
    await expect(byId("gateway-catalog-body").locator("tr")).toHaveCount(2);
    await expect(byId("gateway-catalog-body")).not.toContainText("paid_cloud");
    await page.locator('[data-gw-filter="tools"]').click();
    await expect(byId("gateway-catalog-body").locator("tr")).toHaveCount(2);
    await page.locator('[data-gw-filter="all"]').click();
    await expect(byId("gateway-catalog-body").locator("tr")).toHaveCount(4);

    // Dry-run explain, loopback discovery, and token preflight
    await byId("gw-explain-mode").selectOption("free_only");
    await byId("gw-explain-btn").click();
    await expect(byId("gw-explain-result")).toContainText("unpriced_not_free");
    await expect(byId("gw-explain-result")).toContainText("paid_denied_in_free_mode");
    await expect(byId("gw-explain-result")).toContainText("llama_cpp_local");

    await byId("discover-models-btn").click();
    await expect(byId("gw-discover-list")).toContainText("qwen2.5-local-gguf");
    await expect(byId("gw-discover-list")).toContainText("skipped_remote");

    await byId("gw-est-prompt").fill(JSON.stringify({ check: "release", items: ["migration", "rollback"] }, null, 4));
    await byId("gw-estimate-btn").click();
    await expect(byId("gw-estimate-out")).toContainText("potential_savings_bytes");

    await expect(page.locator(".toast")).toHaveCount(0);
    await page.screenshot({ path: path.join(output, "gateway.png") });
    await byId("theme-toggle").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await page.screenshot({ path: path.join(output, "gateway-light.png") });
    await byId("theme-toggle").click();

    // Inject only response edge cases after capturing the real ledger.
    const routeSelect = byId("gw-explain-route");
    await page.route("**/models/routes", async route => {
      const [first] = await (await route.fetch()).json();
      await route.fulfill({ json: [first, { ...first, name: "other" }] });
    });
    await page.route("**/models/analytics", async route => {
      const data = await (await route.fetch()).json();
      await route.fulfill({ json: { ...data, cost_usd: "0.000000012" } });
    });
    await page.route("**/models/budget", route => route.fulfill({ json: {
      charged_calls: 2, remaining_calls: 1, charged_tokens: 60, remaining_tokens: 100,
      cost_capped: true, charged_nanos: null, remaining_nanos: null,
    } }));
    await byId("refresh-gateway").click();
    await expect(byId("gateway-analytics-box")).toContainText("$0.000000012");
    await expect(byId("gateway-budget-box")).toContainText("Budget locked");
    await routeSelect.selectOption("other|public");
    const presetCount = await page.locator("#gw-presets-list tr").count();
    await byId("refresh-gateway").evaluate(button => { button.click(); button.click(); });
    await expect.poll(() => page.locator("#tab-gateway[aria-busy]").count()).toBe(0);
    await expect(routeSelect).toHaveValue("other|public");
    await expect(routeSelect.locator("option")).toHaveCount(2);
    await expect(page.locator("#gw-presets-list tr")).toHaveCount(presetCount);
    await expect(page.locator("#gateway-analytics-box .metric-kv")).toHaveCount(5);
    expect(errors).toEqual([]);
  } finally {
    mockBackend.close();
    if (app && app.exitCode == null && app.pid) {
      const closed = once(app, "close");
      app.kill();
      await closed;
    }
    fs.rmSync(dir, { recursive: true, maxRetries: 30, retryDelay: 100 });
  }
});

test("agent studio, playground streaming, templates, multi-agent teams, and model arena", async ({ page }) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "agentos-browser-studio-"));
  const profile = path.join(dir, "profile");
  const args = ["--data-dir", profile];
  let app;
  const mockBackend = http.createServer((req, res) => {
    if (req.url === "/v1/chat/completions" && req.method === "POST") {
      let body = "";
      req.on("data", chunk => { body += chunk; });
      req.on("end", () => {
        const parsed = JSON.parse(body || "{}");
        const isStream = Boolean(parsed.stream);
        const wantsSchema = Boolean(parsed.response_format);
        const reply = wantsSchema
          ? JSON.stringify({ summary: "Migration and rollback verified.", ready: true })
          : "Migration steps and rollback checklist verified locally via AgentOS.";
        if (isStream) {
          res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" });
          const chunks = ["Migration steps ", "and rollback checklist ", "verified locally via AgentOS."];
          for (const piece of chunks) {
            res.write("data: " + JSON.stringify({
              id: "chatcmpl-stream-1",
              model: "qwen2.5-local-gguf",
              choices: [{ index: 0, delta: { content: piece }, finish_reason: null }],
            }) + "\n\n");
          }
          res.write("data: " + JSON.stringify({
            id: "chatcmpl-stream-1",
            model: "qwen2.5-local-gguf",
            choices: [{ index: 0, delta: {}, finish_reason: "stop" }],
            usage: { prompt_tokens: 48, completion_tokens: 14, total_tokens: 62 },
          }) + "\n\n");
          res.write("data: [DONE]\n\n");
          res.end();
        } else {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(JSON.stringify({
            id: "chatcmpl-local-2",
            model: "qwen2.5-local-gguf",
            choices: [{ index: 0, message: { role: "assistant", content: reply }, finish_reason: "stop" }],
            usage: { prompt_tokens: 44, completion_tokens: 16, total_tokens: 60 },
          }));
        }
      });
    } else if (req.url === "/api/chat" && req.method === "POST") {
      let body = "";
      req.on("data", chunk => { body += chunk; });
      req.on("end", () => {
        const parsed = JSON.parse(body || "{}");
        const wantsSchema = Boolean(parsed.format);
        const reply = wantsSchema
          ? JSON.stringify({ summary: "Rollback and migration checklist complete.", ready: true })
          : "Ollama confirmed migration and rollback verification checks.";
        setTimeout(() => {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(JSON.stringify({
            model: "llama3.2",
            message: { role: "assistant", content: reply },
            done: true,
            done_reason: "stop",
            prompt_eval_count: 38,
            eval_count: 13,
          }));
        }, 25);
      });
    } else {
      res.writeHead(404);
      res.end();
    }
  });
  await new Promise(resolve => mockBackend.listen(0, "127.0.0.1", resolve));
  const bport = mockBackend.address().port;
  try {
    fs.mkdirSync(output, { recursive: true });
    execFileSync(cli, ["init", ...args], { windowsHide: true });
    const gwPath = path.join(profile, "gateway.json");
    fs.writeFileSync(gwPath, JSON.stringify({
      providers: {
        llama_cpp_local: {
          family: "llama_cpp",
          model: "qwen2.5-local-gguf",
          endpoint: `http://127.0.0.1:${bport}/v1/chat/completions`,
          context_tokens: 8192,
          tier: "local",
          quality_tier: "high",
          streaming: true,
          tools: true,
          structured: true,
          price: { version: "local-zero", input_nanos: 0, output_nanos: 0 },
        },
        ollama_local: {
          family: "ollama",
          model: "llama3.2",
          endpoint: `http://127.0.0.1:${bport}/api/chat`,
          context_tokens: 8192,
          tier: "local",
          quality_tier: "standard",
          streaming: false,
          structured: true,
          price: { version: "local-zero", input_nanos: 0, output_nanos: 0 },
        },
        paid_cloud: {
          family: "openai",
          model: "gpt-4.1",
          secret_env: "AGENTOS_KEY_PAID_NEVER_CALLED",
          context_tokens: 32768,
          tier: "premium",
          quality_tier: "high",
          tools: true,
          structured: true,
          price: { version: "paid", input_nanos: 5000, output_nanos: 15000 },
        },
      },
      routes: {
        "local-studio": {
          classification: "local",
          default_mode: "local_only",
          candidates: ["llama_cpp_local"],
        },
        "arena-bench": {
          classification: "public",
          default_mode: "free_only",
          candidates: ["ollama_local", "paid_cloud"],
        },
      },
      max_calls: 100,
      max_tokens: 400000,
      max_cost_nanos: 0,
    }), { mode: 0o600 });
    if (process.platform !== "win32") fs.chmodSync(gwPath, 0o600);

    app = spawn(cli, ["serve", ...args, "--enable-ui", "--enable-gateway", "--port", "0"], { windowsHide: true });
    const base = "http://127.0.0.1:" + await startingPort(app);
    await expect.poll(async () => {
      try { return (await fetch(base + "/health/ready")).ok; } catch { return false; }
    }).toBe(true);

    const token = fs.readFileSync(path.join(profile, "local.token"), "utf8").trim();
    const errors = [];
    page.on("pageerror", err => errors.push(err.name + ": " + err.message));
    page.on("request", req => {
      const url = new URL(req.url());
      if (url.protocol !== "blob:" && url.origin !== base) errors.push("External request: " + req.url());
    });
    const byId = id => page.locator("#" + id);
    const tab = name => page.locator('[data-tab="' + name + '"]').click();
    const capture = async name => {
      await expect(page.locator(".toast")).toHaveCount(0);
      await page.screenshot({ path: path.join(output, name + ".png") });
    };

    await page.goto(base + "/ui");
    await byId("token-input").fill(token);
    await byId("connect-btn").click();
    await expect(byId("quick-offline-demo")).toBeVisible();

    // 1. Agent Studio: build, save, run live local model, inspect A2A Card & screenshot (dark + light)
    await tab("agents");
    await expect(byId("ag-route").locator("option")).toHaveCount(3);
    await byId("ag-id").fill("release-auditor");
    await byId("ag-name").fill("Release Auditor");
    await byId("ag-exec-mode").selectOption("model_gateway");
    await byId("ag-route").selectOption("local-studio");
    await byId("ag-routing-mode").selectOption("local_only");
    await byId("ag-mem-enabled").check();
    const notesTool = page.locator('#ag-tools-box input[data-ag-tool="read_notes"]');
    await notesTool.check();
    await byId("ag-run-now-btn").click();
    await expect(byId("ag-run-output")).toContainText("Migration steps and rollback checklist verified locally");
    await expect(byId("ag-version-tag")).toContainText("v1 ·");
    await capture("agent-studio");

    await byId("theme-toggle").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await capture("agent-studio-light");
    await byId("theme-toggle").click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");

    await byId("ag-card-btn").click();
    await expect(byId("ag-run-output")).toContainText('"capabilities"');
    await expect(byId("ag-run-output")).toContainText('"streaming": true');

    // 2. Agent Playground: SSE streaming, tool-call visualization, Timeline / Usage / Memory / Diagnosis tabs
    await byId("ag-open-pg-btn").click();
    await expect(byId("tab-playground")).toBeVisible();
    await byId("pg-input").fill("Stream a migration and rollback verification summary.");
    await byId("pg-send-btn").click();
    await expect(byId("pg-thread")).toContainText("Migration steps and rollback checklist verified locally");
    await expect(byId("pg-thread")).toContainText("read_notes");
    await expect(byId("pg-export-report-btn")).toBeEnabled();
    await expect(byId("pg-timeline-box")).toContainText("tool:read_notes");
    await capture("playground");

    await page.locator('[data-pg-itab="usage"]').click();
    await expect(byId("pg-usage-box")).toContainText("44");
    await expect(byId("pg-usage-box")).toContainText("$0.00");
    await page.locator('[data-pg-itab="memory"]').click();
    await expect(byId("pg-memory-box")).toContainText("turn-1");
    await page.locator('[data-pg-itab="diagnosis"]').click();
    await expect(byId("pg-diagnosis-box")).toContainText("succeeded");

    // 3. Agent Templates: verify all 8 templates, instantiate & run Multi-Agent Project Planner team
    await tab("templates");
    await expect(byId("tpl-count")).toHaveText("8");
    await expect(byId("tpl-table-body").locator("tr")).toHaveCount(8);
    await capture("templates");
    const plannerRow = byId("tpl-table-body").locator("tr", { hasText: "Multi-Agent Project Planner" });
    await plannerRow.getByRole("button", { name: "Instantiate & Run" }).click();

    // 4. Multi-Agent Teams: verify team execution, delegation topology SVG, and structured handoffs
    await expect(byId("tab-teams")).toBeVisible();
    await expect(byId("tm-runs-list")).toContainText("project-planner-team");
    await expect(byId("tm-run-detail")).toContainText("4/12 calls");
    await expect(byId("tm-run-detail")).toContainText("specialists -> lead");
    await expect(byId("tm-topology-svg").locator("rect")).toHaveCount(2);
    await capture("teams");

    // 5. Model Arena: compare 2 local models + blocked paid model, inspect SVG latency chart & eval scores
    await tab("arena");
    await expect(byId("ar-banner")).toContainText("Model Gateway active");
    const paidCheckbox = page.locator('#ar-candidates-box input[data-ar-provider="paid_cloud"]');
    await paidCheckbox.check();
    await byId("ar-schema").fill("summary:string, ready:boolean");
    await byId("ar-run-btn").click();
    await expect(byId("ar-results-body").locator("tr")).toHaveCount(3);
    await expect(byId("ar-results-body")).toContainText("paid_authorization_required");
    await expect(byId("ar-results-body").locator("tr", { hasText: "llama_cpp_local" })).toContainText("json:ok");
    await expect(byId("ar-results-body").locator("tr", { hasText: "ollama_local" })).toContainText("json:ok");
    await expect(byId("ar-chart-box").locator("svg.chart-svg")).toBeVisible();
    await expect(byId("ar-chart-box")).toContainText("llama_cpp_local");
    await expect(byId("ar-chart-box")).toContainText("ollama_local");
    await capture("arena");

    expect(errors).toEqual([]);
  } finally {
    mockBackend.close();
    if (app && app.exitCode == null && app.pid) {
      const closed = once(app, "close");
      app.kill();
      await closed;
    }
    fs.rmSync(dir, { recursive: true, maxRetries: 30, retryDelay: 100 });
  }
});
