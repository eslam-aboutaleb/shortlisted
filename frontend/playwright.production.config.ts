import { defineConfig } from "@playwright/test";
import acceptance from "./playwright.acceptance.config";

// Same real API, PostgreSQL and local scripted provider as acceptance tests.
// Only the frontend is replaced by the production artifact and upgrade harness.
export default defineConfig({
  ...acceptance,
  testDir: "./e2e",
  testMatch: "production-no-msw.spec.ts",
  outputDir: "test-results-production",
  reporter: [
    ["list"],
    ["html", { open: "never", outputFolder: "playwright-report-production" }],
  ],
  use: {
    baseURL: "http://127.0.0.1:15179",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: [
    ...(Array.isArray(acceptance.webServer) ? acceptance.webServer.slice(0, 2) : []),
    {
      command: "pnpm build && node scripts/preview-production-tests.mjs",
      url: "http://127.0.0.1:15179/",
      reuseExistingServer: false,
      timeout: 60_000,
      env: { APP_API_ORIGIN: "http://127.0.0.1:18110" },
    },
  ],
});
