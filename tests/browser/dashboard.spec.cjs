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

test("connect, publish, replay, fork, approve and inspect a local report", async ({ page, browser }) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "agentos-browser-"));
  const profile = path.join(dir, "profile");
  const args = ["--data-dir", profile];
  let app;
  try {
    execFileSync(cli, ["init", ...args], { windowsHide: true });
    app = spawn(cli, ["serve", ...args, "--enable-ui", "--enable-artifacts", "--port", "0"], { windowsHide: true });
    const base = "http://127.0.0.1:" + await startingPort(app);
    await expect.poll(async () => {
      try { return (await fetch(base + "/health/ready")).ok; } catch { return false; }
    }).toBe(true);

    const requests = [], errors = [];
    page.on("pageerror", err => errors.push(err.name));
    page.on("request", req => {
      const url = new URL(req.url());
      if (url.origin !== base) errors.push("External request");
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
    await byId("token-input").fill("invalid");
    await byId("token-input").press("Enter");
    await expect(byId("conn-status")).toHaveText("Auth failed");
    await expect(byId("token-input")).toHaveValue("");
    const start = requests.length;
    const token = fs.readFileSync(path.join(profile, "local.token"), "utf8").trim();
    await byId("token-input").fill(token);
    await byId("connect-btn").click();
    await expect(byId("overview-runs-list")).toHaveText("No runs yet.");
    expect(requests.slice(start).sort()).toEqual([
      "/api/v1/metrics", "/api/v1/runs", "/api/v1/tools", "/api/v1/workspaces/local",
    ]);
    console.log("Chrome", browser.version(), "initial requests excluding deliberate failed sign-in", requests.length - 1);
    expect(await page.evaluate(secret => {
      return [document.body.outerHTML, JSON.stringify(localStorage), JSON.stringify(sessionStorage),
        document.querySelector("#token-input").value].some(value => value.includes(secret));
    }, token)).toBe(false);

    await byId("open-studio").click();
    await byId("wf-json").fill('{"nodes":[null]}');
    await expect(byId("wf-feedback")).toContainText("16 nodes");
    await expect(byId("add-agent-btn")).toBeDisabled();
    await byId("wf-json").fill("{");
    await expect(byId("wf-feedback")).toHaveText("JSON Error");
    await byId("load-template-btn").click();
    const node = page.getByRole("button", { name: "Edit user-checklist" });
    await byId("wf-id").fill("../bad");
    await byId("validate-wf-btn").click();
    await expect(byId("wf-feedback")).toHaveText("Invalid");
    await byId("wf-id").fill("release-review");
    await node.press("Enter");
    await expect(node).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByLabel("Node ID", { exact: true })).toHaveValue("user-checklist");
    await byId("validate-wf-btn").click();
    await expect(byId("wf-feedback")).toHaveText(/^Valid /);
    await byId("publish-wf-btn").click();
    await expect(byId("selected-run-title")).toContainText("succeeded");
    await expect(page.locator(".attempt")).toHaveCount(3);
    await expect(byId("run-subpanel")).toContainText("fence");
    await byId("replay-run-btn").click();
    await expect(page.locator("#run-subpanel .toolbar .pill")).toHaveText("match");
    await expect(page.locator(".diff-table tbody tr")).toHaveCount(3);
    await page.locator('[data-subtab="checkpoints"]').click();
    const fork = page.getByRole("button", { name: "Fork Run" }).first();
    page.once("dialog", dialog => dialog.dismiss());
    await fork.click();
    await expect(byId("runs-count")).toHaveText("1");
    page.once("dialog", dialog => dialog.accept());
    await fork.click();
    await expect(byId("runs-count")).toHaveText("2");
    await expect(byId("selected-run-title")).toContainText("succeeded");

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
    await page.getByRole("button", { name: "Approve", exact: true }).click();
    await expect.poll(async () => {
      await byId("refresh-approvals").click();
      return page.locator("#artifacts-list button").count();
    }).toBe(1);
    await page.locator("#artifacts-list button").click();
    await expect(byId("artifact-detail")).toContainText('"sha256"');
    await tab("runs");
    await expect(byId("selected-run-title")).toContainText("succeeded");
    await capture("attempts");
    await tab("editor");
    await byId("publish-wf-btn").click();
    await expect(byId("selected-run-title")).toContainText("waiting_approval");
    await byId("review-run-btn").click();
    await page.getByRole("button", { name: "Deny", exact: true }).click();
    await expect(page.getByRole("button", { name: "Deny", exact: true })).toHaveCount(0);
    await expect(page.locator("#artifacts-list button")).toHaveCount(1);
    await tab("runs");
    await expect(byId("selected-run-title")).toContainText("failed");
    await page.locator('[data-subtab="diagnosis"]').click();
    await expect(byId("run-subpanel")).toContainText("approval_denied");
    await expect(byId("run-subpanel")).toContainText("Fork Safe Checkpoint");
    await capture("diagnosis");
    await tab("overview");
    await expect(byId("overview-runs-count")).toHaveText("4");
    await expect(byId("outcomes")).toContainText("failed");
    await capture("dashboard");
    await page.locator("#overview-runs-list button").first().click();
    await expect(byId("selected-run-title")).toContainText("failed");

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
    await expect(page.locator("#run-subpanel .toolbar .pill")).toHaveText("incomplete");
    await expect(byId("run-subpanel")).toContainText("uncaptured_memory");
    await page.setViewportSize({ width: 390, height: 820 });
    for (const name of ["editor", "runs", "approvals", "observability", "gateway", "schedules", "security", "overview"]) {
      await tab(name);
      await expect(byId("tab-" + name)).toBeVisible();
      await expect(byId("tab-" + name)).not.toHaveAttribute("aria-busy", "true");
      expect(await page.evaluate(() => document.body.scrollWidth), name).toBeLessThanOrEqual(390);
    }
    await capture("mobile");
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

test("free and budget model gateway studio, discovery, explain and token preflight", async ({ page }) => {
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
    } else {
      res.writeHead(404);
      res.end();
    }
  });
  await new Promise(resolve => mockBackend.listen(0, "127.0.0.1", resolve));
  const bport = mockBackend.address().port;
  try {
    execFileSync(cli, ["init", ...args], { windowsHide: true });
    fs.writeFileSync(path.join(profile, "gateway.json"), JSON.stringify({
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
    }));

    app = spawn(cli, ["serve", ...args, "--enable-ui", "--enable-gateway", "--port", "0"], { windowsHide: true });
    const base = "http://127.0.0.1:" + await startingPort(app);
    await expect.poll(async () => {
      try { return (await fetch(base + "/health/ready")).ok; } catch { return false; }
    }).toBe(true);

    const errors = [];
    page.on("pageerror", err => errors.push(err.name));
    page.on("request", req => {
      const url = new URL(req.url());
      if (url.origin !== base) errors.push("External request");
    });

    const byId = id => page.locator("#" + id);
    await page.goto(base + "/ui");
    const token = fs.readFileSync(path.join(profile, "local.token"), "utf8").trim();
    await byId("token-input").fill(token);
    await byId("connect-btn").click();
    await expect(byId("quick-offline-demo")).toBeVisible();

    await page.locator('[data-tab="gateway"]').click();
    await expect(byId("gateway-state-banner")).toContainText("Model Gateway active");
    await expect(byId("gw-presets-list")).toContainText("llama.cpp Server");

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
