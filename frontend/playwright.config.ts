import { defineConfig, devices } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

/**
 * Browser E2E configuration.
 *
 * Two servers: the API (for the shell) and the fake ATS (as a browser target).
 * Both are loopback-bound, so the suite needs no network access.
 *
 * The fake ATS is started as a real child process rather than in-process so the
 * suite exercises the same start path `make fake-ats` does.
 */
// 8000 is the app default, but a container on this host already holds it.
// Overridable rather than hard-coded so a collision needs no code change.
const API_PORT = Number(process.env.E2E_API_PORT ?? 8010);
const FAKE_ATS_PORT = Number(process.env.E2E_FAKE_ATS_PORT ?? 8931);
const UI_PORT = Number(process.env.E2E_UI_PORT ?? 5173);
const MOCK_UI_PORT = Number(process.env.E2E_MOCK_UI_PORT ?? 5174);
const REAL_SPECS = ["shell.spec.ts", "performance.spec.ts"];

// Absolute paths: `webServer.cwd` is resolved against the *playwright
// process*, not the config file, so a relative path works from one directory
// and fails from another.
/**
 * The SPA is served by Vite; the API is a separate origin the tests call
 * directly. Note that Playwright treats *any* HTTP response from a
 * `webServer.url` as "up", including a 404 from some other process that happens
 * to hold the port - so these ports must be genuinely ours.
 */
const API_BASE = `http://127.0.0.1:${API_PORT}`;
const FRONTEND_DIR = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(FRONTEND_DIR, "..");
const BACKEND_DIR = resolve(REPO_ROOT, "backend");
const VENV_PYTHON = resolve(BACKEND_DIR, ".venv/bin/python");

if (process.env.CI && process.argv.some((arg) => arg.startsWith("--update-snapshots"))) {
  throw new Error(
    "CI compares committed baselines; update snapshots locally and review the diff.",
  );
}

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : [["list"]],
  timeout: 30_000,
  expect: { timeout: 7_500 },
  // Visual baselines live in `e2e/baselines/` and are committed;
  // regenerate intentionally with `pnpm exec playwright test e2e/visual.spec.ts -g "visual baselines" --update-snapshots`
  // and review the diff in the commit.
  snapshotPathTemplate: "{testDir}/baselines/{platform}/{arg}{ext}",
  use: {
    baseURL: `http://127.0.0.1:${UI_PORT}`,
    timezoneId: "UTC",
    locale: "en-US",
    reducedMotion: "reduce",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
  },
  projects: [
    {
      name: "real",
      testMatch: REAL_SPECS,
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "mocked",
      testIgnore: [...REAL_SPECS, "production-no-msw.spec.ts"],
      use: { ...devices["Desktop Chrome"], baseURL: `http://127.0.0.1:${MOCK_UI_PORT}` },
    },
  ],
  webServer: [
    {
      // The fake ATS also acts as the egress-guard target host.
      command: `"${VENV_PYTHON}" -m tests.fake_ats.server --port ${FAKE_ATS_PORT}`,
      cwd: REPO_ROOT,
      url: `http://127.0.0.1:${FAKE_ATS_PORT}/`,
      reuseExistingServer: !process.env.CI,
      timeout: 30_000,
    },
    {
      command:
        `cd "${BACKEND_DIR}" && .venv/bin/uvicorn app.interfaces.api.app:create_app ` +
        `--factory --host 127.0.0.1 --port ${API_PORT}`,
      url: `${API_BASE}/api/health`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: {
        APP_ENVIRONMENT: "local",
        // Real shell checks exercise infrastructure, with no paid health probes.
        APP_LLM__API_KEY: "",
        APP_SERVER__HOST: "127.0.0.1",
        APP_SERVER__PORT: String(API_PORT),
        ...(process.env.E2E_DATABASE_URL
          ? { APP_DATABASE__URL: process.env.E2E_DATABASE_URL }
          : {}),
        ...(process.env.E2E_DATABASE_SYNC_URL
          ? { APP_DATABASE__SYNC_URL: process.env.E2E_DATABASE_SYNC_URL }
          : {}),
        // The API's own origin must be reachable from the browser page.
        APP_BROWSER__ALWAYS_ALLOWED_HOSTS: '["localhost","127.0.0.1"]',
        APP_BROWSER__ALLOWED_LOCAL_PORTS: `[${UI_PORT},${API_PORT},${FAKE_ATS_PORT}]`,
      },
    },
    {
      command: `pnpm dev --port ${UI_PORT} --strictPort`,
      cwd: FRONTEND_DIR,
      // Vite proxies /api to this origin; without it the SPA 404s.
      env: { APP_API_ORIGIN: API_BASE },
      url: `http://127.0.0.1:${UI_PORT}/`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      command: `pnpm dev:e2e --port ${MOCK_UI_PORT} --strictPort`,
      cwd: FRONTEND_DIR,
      env: { APP_API_ORIGIN: API_BASE },
      url: `http://127.0.0.1:${MOCK_UI_PORT}/`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});
