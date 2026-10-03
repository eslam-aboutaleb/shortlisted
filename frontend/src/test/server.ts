/** Shared MSW handlers. Phase 1 endpoints return the real 501 problem body. */

import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";

export const problem = (status: number, code: string, detail: string) =>
  HttpResponse.json(
    {
      type: `https://job-agent.local/problems/${code}`,
      title: "Error",
      status,
      code,
      detail,
    },
    { status },
  );

export const handlers = [
  http.get("/api/health", () =>
    HttpResponse.json({
      status: "ok",
      service: "job-agent",
      version: "0.1.0",
      environment: "test",
      time: new Date().toISOString(),
    }),
  ),
  http.get("/api/health/ready", () =>
    HttpResponse.json({
      status: "ready",
      dependencies: [
        { name: "database", healthy: true, latency_ms: 1.2 },
        { name: "redis", healthy: true, latency_ms: 0.4 },
        {
          name: "llm_gateway",
          healthy: false,
          detail: "no API key configured (optional)",
        },
      ],
      checked_at: new Date().toISOString(),
    }),
  ),
  ...["/api/jobs", "/api/applications", "/api/answer-bank", "/api/dashboard/summary"].map(
    (path) =>
      http.get(path, () =>
        problem(
          501,
          "not_implemented",
          `GET ${path} is declared but not yet implemented.`,
        ),
      ),
  ),
];

export const server = setupServer(...handlers);
