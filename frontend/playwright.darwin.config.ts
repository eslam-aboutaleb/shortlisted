import { defineConfig } from "@playwright/test";
import base from "./playwright.config";

/**
 * The darwin visual regeneration config.
 *
 * Visual baselines are pictures of the mocked SPA (MSW answers every API
 * call), so regenerating them needs the Vite mock server and nothing else.
 * The base config also starts the fake ATS and the real API, which need the
 * backend venv, Postgres and Redis: none of that exists on the macOS runner
 * and none of it changes a pixel of a mocked page.
 */
const MOCK_UI_PORT = Number(process.env.E2E_MOCK_UI_PORT ?? 5174);

export default defineConfig({
  ...base,
  webServer: (Array.isArray(base.webServer) ? base.webServer : []).filter((server) =>
    String(server.url ?? "").includes(`:${MOCK_UI_PORT}/`),
  ),
});
