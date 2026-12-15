const { defineConfig } = require("@playwright/test");

module.exports = defineConfig({
  timeout: 90000,
  expect: { timeout: 10000 },
  outputDir: "../../output/playwright/tests",
  use: {
    channel: process.env.AGENTOS_BROWSER_CHANNEL || "chrome",
    viewport: { width: 1440, height: 940 },
    trace: "off",
    video: "off",
    screenshot: "off",
  },
});
