import { defineConfig } from "@playwright/test";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const frontend = dirname(fileURLToPath(import.meta.url));
const root = resolve(frontend, "..");
const python = resolve(root, "backend/.venv/bin/python");
const databasePort = process.env.POSTGRES_PORT ?? "5432";
const models = Object.fromEntries(
  [
    "EXTRACTION",
    "CLASSIFICATION",
    "EMBEDDINGS",
    "JOB_MATCHING",
    "ANSWER_GENERATION",
    "VALIDATION",
  ].map((role) => [`APP_LLM__MODELS__${role}`, "fixture/model"]),
);
export default defineConfig({
  testDir: "./e2e-acceptance",
  outputDir: "test-results-acceptance",
  workers: 1,
  timeout: 45000,
  use: { baseURL: "http://127.0.0.1:15178", headless: true, trace: "retain-on-failure" },
  webServer: [
    {
      command: `"${python}" -m tests.fake_ats.server --port 18931`,
      cwd: root,
      url: "http://127.0.0.1:18931/",
      reuseExistingServer: false,
    },
    {
      command: `"${python}" -m uvicorn tests.fixtures.acceptance_app:app_factory --factory --host 127.0.0.1 --port 18110`,
      cwd: root,
      url: "http://127.0.0.1:18110/api/health",
      reuseExistingServer: false,
      env: {
        ...models,
        PYTHONPATH: `${resolve(root, "backend")}:${root}`,
        APP_ENVIRONMENT: "test",
        APP_DATABASE__URL:
          process.env.E2E_DATABASE_URL ??
          `postgresql+asyncpg://jobagent:jobagent@127.0.0.1:${databasePort}/jobagent`,
        APP_DATABASE__SYNC_URL:
          process.env.E2E_DATABASE_SYNC_URL ??
          `postgresql+psycopg://jobagent:jobagent@127.0.0.1:${databasePort}/jobagent`,
        APP_SECURITY__MASTER_KEY: "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
        ACCEPTANCE_ATS_URL: "http://127.0.0.1:18931/",
      },
    },
    {
      // The task worker: CV extraction is published to the `profiles`
      // queue and only a consumer turns an upload into a profile. It
      // has no HTTP port of its own, so it declares no `url`: probing
      // the API's health endpoint here would collide with the API's
      // own entry, which already owns that URL. Celery's broker retry
      // covers the startup race, and the broker holds the task until
      // the worker is up to claim it.
      command: `"${python}" -m celery -A tests.fixtures.acceptance_worker:celery_app worker -Q applications,profiles --concurrency=1 --loglevel=warning`,
      cwd: root,
      env: {
        ...models,
        PYTHONPATH: `${resolve(root, "backend")}:${root}`,
        APP_ENVIRONMENT: "test",
        APP_DATABASE__URL:
          process.env.E2E_DATABASE_URL ??
          `postgresql+asyncpg://jobagent:jobagent@127.0.0.1:${databasePort}/jobagent`,
        APP_DATABASE__SYNC_URL:
          process.env.E2E_DATABASE_SYNC_URL ??
          `postgresql+psycopg://jobagent:jobagent@127.0.0.1:${databasePort}/jobagent`,
        APP_SECURITY__MASTER_KEY: "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
        ACCEPTANCE_ATS_URL: "http://127.0.0.1:18931/",
      },
    },
    {
      command: "pnpm dev --port 15178 --strictPort",
      cwd: frontend,
      url: "http://127.0.0.1:15178/",
      reuseExistingServer: false,
      env: { APP_API_ORIGIN: "http://127.0.0.1:18110" },
    },
  ],
});
