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

const JOB_SUMMARY = {
  title: "Senior Backend Engineer",
  company: "Example Labs",
  source: "greenhouse",
  url: "https://boards.example.test/jobs/example-job",
  status: "SCORED",
  remote_type: "REMOTE",
  employment_type: "FULL_TIME",
  seniority: "SENIOR",
  location: ["Cairo, Egypt"],
  tags: ["python", "postgres"],
  posted_at: "2026-10-01T09:00:00Z",
  discovered_at: "2026-10-03T08:00:00Z",
  deadline: null,
  apply_url: "https://boards.example.test/jobs/example-job/apply",
  easy_apply: true,
  salary: {
    original: 0,
    min: 90000,
    max: 110000,
    currency: "USD",
    period: "YEARLY",
    raw: "$90k–$110k",
  },
  fit_score: 82,
  fit_weighted_score: 0.86,
  strengths: ["Python", "PostgreSQL"],
  gaps: ["Kubernetes"],
};

const APPLICATION_SUMMARIES = [
  {
    id: "app-1",
    job_id: "example-job",
    status: "READY_FOR_REVIEW",
    mode: "REVIEW_AND_SUBMIT",
    attempt: 1,
    created_at: "2026-10-03T08:10:00Z",
    updated_at: "2026-10-03T09:40:00Z",
    blocked_reason: null,
  },
  {
    id: "app-2",
    job_id: "example-job-2",
    status: "SUBMITTED",
    mode: "REVIEW_AND_SUBMIT",
    attempt: 1,
    created_at: "2026-10-02T11:00:00Z",
    updated_at: "2026-10-02T16:25:00Z",
    blocked_reason: null,
  },
  {
    id: "app-3",
    job_id: "example-job-3",
    status: "BLOCKED",
    mode: "REVIEW_AND_SUBMIT",
    attempt: 2,
    created_at: "2026-10-01T10:00:00Z",
    updated_at: "2026-10-01T10:30:00Z",
    blocked_reason: "A required question needs your answer.",
  },
];

const ANSWERS = [
  {
    id: "answer-1",
    field_id: "first_name",
    question_text: "First name",
    value: "Eslam",
    origin: "PROFILE",
    needs_user_input: false,
    edited_by_user: false,
  },
  {
    id: "answer-2",
    field_id: "years_experience",
    question_text: "How many years of Python experience do you have?",
    value: "6 years of production Python across ingestion and RAG services.",
    origin: "CV_FACT",
    needs_user_input: false,
    edited_by_user: false,
  },
  {
    id: "answer-3",
    field_id: "work_authorization",
    question_text: "Are you authorized to work in this country?",
    value: null,
    origin: "NEEDS_USER",
    needs_user_input: true,
    edited_by_user: false,
  },
];

const PLAN = {
  job_id: "example-job",
  application_id: "app-1",
  resume_id: "resume-1",
  mode: "REVIEW_AND_SUBMIT",
  complexity: 3,
  warnings: ["Work authorization requires confirmation."],
  fields: [
    {
      field_id: "first_name",
      label: "First name",
      kind: "text",
      required: true,
      category: "identity",
      answer: "Eslam",
      origin: "PROFILE",
      confidence: 1,
      evidence_ids: [],
      resume_id: null,
      options: [],
      step_index: 0,
    },
    {
      field_id: "years_experience",
      label: "Years of Python experience",
      kind: "textarea",
      required: true,
      category: "experience",
      answer: "6 years of production Python.",
      origin: "CV_FACT",
      confidence: 0.9,
      evidence_ids: ["fact-python", "fact-rag"],
      resume_id: null,
      options: [],
      step_index: 1,
    },
    {
      field_id: "work_authorization",
      label: "Work authorization",
      kind: "select",
      required: true,
      category: "eligibility",
      answer: "",
      origin: "NEEDS_USER",
      confidence: 0,
      evidence_ids: [],
      resume_id: null,
      options: ["Yes", "No", "Require sponsorship"],
      step_index: 1,
    },
  ],
};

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
      return problem(500, "internal_error", "Your preferences could not be saved.", {
        trace_id: "e2e-trace-settings-500",
      });
    }
    const body = (await request.json()) as Record<string, unknown>;
    return HttpResponse.json({ ...body, version: 2 });
  }),

  http.get("/api/jobs", () =>
    HttpResponse.json({
      items: [{ id: "example-job", ...JOB_SUMMARY }],
      next_cursor: null,
      has_more: false,
    }),
  ),

  http.get("/api/jobs/:jobId", ({ params }) =>
    HttpResponse.json({
      ...JOB_SUMMARY,
      id: String(params.jobId),
      description_text: "Build ingestion pipelines in Python and Go.",
      requirements: ["Python", "PostgreSQL"],
      preferred_requirements: ["Kubernetes"],
      skills: ["Python", "Go", "PostgreSQL"],
      fit_model_version: "fit-1",
      fit_prompt_version: null,
      explanations: [
        "Strong Python match: 6 years of production Python in the CV.",
        "PostgreSQL appears in 3 career facts.",
      ],
    }),
  ),

  http.get("/api/applications", () =>
    HttpResponse.json({
      items: APPLICATION_SUMMARIES,
      next_cursor: null,
      has_more: false,
    }),
  ),

  http.get("/api/applications/:applicationId", ({ params }) =>
    HttpResponse.json({
      application_id: String(params.applicationId),
      status: "READY_FOR_REVIEW",
      mode: "REVIEW_AND_SUBMIT",
      plan: PLAN,
      checkpoint: null,
      pause: null,
      steps_filled: [0, 1],
      fields_filled: ["first_name", "email", "phone"],
      attachments: ["resume-1"],
      screenshots: [],
    }),
  ),

  http.get("/api/applications/:applicationId/answers", ({ params }) =>
    HttpResponse.json({ application_id: String(params.applicationId), answers: ANSWERS }),
  ),

  http.get("/api/dashboard/summary", () =>
    HttpResponse.json({
      new_matches: 7,
      shortlisted: 3,
      ready_to_apply: 1,
      applied: 4,
      needs_your_input: 1,
      card_statuses: {
        new_matches: ["DISCOVERED", "NORMALIZED", "ENRICHED", "SCORED"],
        shortlisted: ["SHORTLISTED"],
        ready_to_apply: ["READY_FOR_REVIEW"],
        applied: ["SUBMITTED"],
        needs_your_input: ["BLOCKED", "SUBMISSION_UNCERTAIN"],
      },
      recommendations: [
        {
          job_id: "example-job",
          title: "Senior Backend Engineer",
          company: "Example Labs",
          company_normalized: "example labs",
          location: "Cairo, Egypt",
          remote_type: "REMOTE",
          source: "greenhouse",
          url: "https://boards.example.test/jobs/example-job",
          score: 82,
          weighted_score: 0.86,
          strengths: ["Python", "PostgreSQL"],
          gaps: ["Kubernetes"],
        },
      ],
    }),
  ),

  // `/api/answer-bank` is the one path on this list that is still a genuine
  // scaffold: no router has replaced it yet, so 501 is the honest answer and
  // the frontend renders "Not available yet" rather than an empty state that
  // would look like "you have no saved answers".
  http.get("/api/answer-bank", () =>
    problem(
      501,
      "not_implemented",
      "GET /api/answer-bank is declared but not yet implemented.",
    ),
  ),
];
