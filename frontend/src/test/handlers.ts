/**
 * Shared MSW handler definitions.
 *
 * Environment-agnostic: the same handlers back the Node
 * server (vitest) and the browser worker (Playwright e2e,
 * flag-gated via `localStorage["job-agent.msw"]`). They
 * mirror the API surface the frontend has been built
 * against so far: health/readiness, the onboarding
 * wizard's endpoints, and 501s for everything else.
 *
 * Scenario steering: a test can send the
 * `x-test-scenario` request header (Playwright's
 * `page.setExtraHTTPHeaders`) to make a handler answer
 * with a specific failure - a 500, a network error, a
 * malformed body - without the app knowing it is being
 * tested. The default (no header) is always the happy
 * path.
 */

import { HttpResponse, http } from "msw";

/** The header a test uses to steer a handler into a failure mode. */
export const SCENARIO_HEADER = "x-test-scenario";

function scenario(request: Request): string | null {
  return request.headers.get(SCENARIO_HEADER);
}

export const problem = (
  status: number,
  code: string,
  detail: string,
  extra?: {
    trace_id?: string;
    rule?: string;
    prompt?: string;
  },
) =>
  HttpResponse.json(
    {
      type: `https://job-agent.local/problems/${code}`,
      title: "Error",
      status,
      code,
      detail,
      ...extra,
    },
    { status },
  );

/** The profile extracted from the fixture CV. */
export const PROFILE = {
  full_name: "Eslam Aboutaleb",
  email: "eslam@example.com",
  phone: null,
  location_city: "Cairo",
  location_country: "Egypt",
  headline: "Frontend Engineer",
  summary: "Builds accessible, tested frontends.",
  links: [],
  original_resume_id: "resume-1",
  extracted_at: "2026-10-04T00:00:00.000Z",
} as const;

/** The stored settings the wizard reads and merges into. */
export const SETTINGS = {
  version: 1,
  included_roles: [],
  excluded_roles: [],
  role_aliases: {},
  locations: [],
  remote_scope: "unknown",
  employment_types: [],
  seniority_levels: [],
  min_experience_years: 0,
  salary_floors: {},
  require_disclosed_salary: false,
  excluded_companies: { names: [], mode: "exact" },
  preferred_companies: { names: [], mode: "exact" },
  max_age_days: 14,
  complexity_ceiling: "5",
  technologies: [],
  languages: [],
  industries: [],
  limits: { discover: 50, shortlist: 25, prepare: 10, submit: 5 },
} as const;

function readiness() {
  return HttpResponse.json({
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
  });
}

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

  http.get("/api/health/ready", ({ request }) => {
    switch (scenario(request)) {
      case "readiness-500":
        return problem(500, "internal_error", "The readiness check failed.", {
          trace_id: "e2e-trace-readiness-500",
        });
      case "readiness-network":
        // Simulates the API being unreachable: the
        // request itself fails, no response at all.
        return HttpResponse.error();
      case "readiness-malformed":
        // A proxy in front of the LLM gateway answered
        // with HTML instead of JSON.
        return new HttpResponse("<html>502 Bad Gateway</html>", {
          status: 502,
          headers: { "content-type": "text/html" },
        });
      default:
        return readiness();
    }
  }),

  http.post("/api/resumes", ({ request }) => {
    if (scenario(request) === "resume-blocked") {
      return problem(403, "blocked", "The upload was refused by policy.", {
        rule: "resume.file_type",
      });
    }
    return HttpResponse.json({
      id: "resume-1",
      filename: "cv.pdf",
      content_type: "application/pdf",
      content_hash: "e2e-fixture-hash",
      size_bytes: 1024,
      is_scanned: true,
      page_count: 1,
      warnings: [],
      already_stored: false,
    });
  }),

  http.get("/api/profile", () => HttpResponse.json(PROFILE)),
  http.get("/api/profile/facts", () => HttpResponse.json([])),

  http.get("/api/settings", () => HttpResponse.json(SETTINGS)),

  http.put("/api/settings", async ({ request }) => {
    if (scenario(request) === "settings-500") {
      return problem(
        500,
        "internal_error",
        "Your preferences could not be saved.",
        { trace_id: "e2e-trace-settings-500" },
      );
    }
    const body = (await request.json()) as Record<string, unknown>;
    return HttpResponse.json({ ...body, version: 2 });
  }),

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
