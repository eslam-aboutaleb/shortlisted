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
const UI_PORT = 5173;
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
export default defineConfig({
    testDir: "./e2e",
    fullyParallel: false,
    forbidOnly: !!process.env.CI,
    retries: process.env.CI ? 1 : 0,
    workers: 1,
    reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : [["list"]],
    timeout: 30_000,
    expect: { timeout: 7_500 },
    use: {
        baseURL: `http://127.0.0.1:${UI_PORT}`,
        trace: "retain-on-failure",
        screenshot: "only-on-failure",
        video: "retain-on-failure",
    },
    projects: [
        {
            name: "chromium",
            use: { ...devices["Desktop Chrome"] },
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
            command: `cd "${BACKEND_DIR}" && .venv/bin/uvicorn app.interfaces.api.app:create_app ` +
                `--factory --host 127.0.0.1 --port ${API_PORT}`,
            url: `${API_BASE}/api/health`,
            reuseExistingServer: !process.env.CI,
            timeout: 60_000,
            env: {
                APP_ENVIRONMENT: "local",
                APP_SERVER__HOST: "127.0.0.1",
                APP_SERVER__PORT: String(API_PORT),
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
            reuseExistingServer: !process.env.CI,
            timeout: 60_000,
        },
    ],
});
