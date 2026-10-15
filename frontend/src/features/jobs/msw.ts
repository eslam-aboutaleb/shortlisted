/**
 * MSW fixtures and handlers for the jobs feature.
 *
 * The shared handler set (`src/test/handlers.ts`) serves the
 * endpoints every route needs; this module adds the builders a test
 * needs to vary one posting, one page or one failure, and re-exports
 * the problem helper so a test asserts against the RFC 7807 body the
 * backend actually sends.
 *
 * The fixtures mirror the API's response models field for field, so
 * a test that steers a scenario is steering the real contract.
 */

import { http, HttpResponse } from "msw";

import type { JobDetail, JobListResponse, JobSalary, JobSummary } from "@/lib/api";
import { problem } from "@/test/handlers";

export { problem };

/** A money amount as the API sends it: a decimal string in a currency. */
export function money(amount: string, currency = "USD") {
  return { amount, currency };
}

/**
 * A salary the posting disclosed, as `SalaryPayload` nests it.
 *
 * `amount` is a decimal *string*: the backend refuses to send a
 * currency as a float, so a fixture that sent `"90000"` as a number
 * would be asserting a contract the server does not honour.
 */
export function salary(overrides: Partial<JobSalary> = {}): JobSalary {
  return {
    original: {
      min: money("90000"),
      max: money("110000"),
      currency: "USD",
      period: "YEARLY",
      raw_text: "$90k–$110k",
    },
    normalized: {
      annual: { min: money("90000"), max: money("110000") },
      monthly: { min: money("7500"), max: money("9166") },
    },
    converted: { egp: null, usd: null },
    bonus: null,
    equity_raw: null,
    state: "SALARY_KNOWN",
    ...overrides,
  };
}

/** A posting that disclosed nothing at all: the field is present, the figures are not. */
export function unknownSalary(): JobSalary {
  return {
    original: { min: null, max: null, currency: null, period: "UNKNOWN", raw_text: null },
    normalized: { annual: null, monthly: null },
    converted: { egp: null, usd: null },
    bonus: null,
    equity_raw: null,
    state: "SALARY_UNKNOWN",
  };
}

/** One posting in a list, as the API returns it. */
export function jobSummary(overrides: Partial<JobSummary> & { id: string }): JobSummary {
  return {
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
    salary: salary(),
    fit_score: 82,
    fit_weighted_score: 0.86,
    strengths: ["Python", "PostgreSQL"],
    gaps: ["Kubernetes"],
    fit_dimension_scores: [],
    ...overrides,
  };
}

/**
 * A posting that states no salary and has never been scored.
 *
 * The two nulls are the fixture's whole purpose: `salary: null` is a
 * posting that never said what it pays, and `fit_score: null` is a
 * posting no analysis has run against. Both must render as "not
 * stated"/"not scored yet" and neither may render as 0.
 */
export function unstatedJobSummary(overrides: Partial<JobSummary> = {}): JobSummary {
  return jobSummary({
    id: "quiet-harbor",
    title: "Platform Engineer",
    company: "Quiet Harbor",
    url: "https://boards.example.test/jobs/quiet-harbor",
    status: "DISCOVERED",
    remote_type: "HYBRID",
    seniority: "MID",
    location: ["Berlin, Germany"],
    apply_url: null,
    easy_apply: false,
    salary: null,
    fit_score: null,
    fit_weighted_score: null,
    strengths: [],
    gaps: [],
    ...overrides,
  });
}

/** One posting in full, with the analysis the ranking layer stored. */
export function jobDetail(overrides: Partial<JobDetail> = {}): JobDetail {
  return {
    ...jobSummary({ id: "example-job" }),
    description_text:
      "Build ingestion pipelines in Python and Go, own them in production, and keep them boring.",
    requirements: ["Python", "PostgreSQL"],
    preferred_requirements: ["Kubernetes"],
    skills: ["Python", "Go", "PostgreSQL"],
    fit_model_version: "fit-1",
    fit_prompt_version: null,
    explanations: [
      {
        kind: "strength",
        text: "Strong Python match: 6 years of production Python in the CV.",
      },
      { kind: "reason", text: "PostgreSQL appears in 3 career facts." },
      { kind: "gap", text: "Kubernetes is not in the CV." },
    ],
    ...overrides,
  };
}

/** One page of postings. */
export function jobList(
  items: JobSummary[],
  overrides: Partial<JobListResponse> = {},
): JobListResponse {
  return { items, next_cursor: null, has_more: false, ...overrides };
}

/**
 * Handlers for the jobs endpoints, recording the requests they saw so
 * a test can assert which query parameters the page sent and how many
 * writes it made.
 */
export interface JobHandlerOptions {
  /** Pages returned in order, one per `cursor` request. */
  readonly pages?: JobListResponse[];
  readonly details?: Record<string, JobDetail>;
  /** Recorded query strings, one per list request. */
  readonly listQueries?: string[];
  /** Recorded `POST`/`DELETE` paths. */
  readonly writes?: string[];
  /** The problem the shortlist write returns, or `null` to succeed. */
  readonly shortlistRefusal?: {
    status: number;
    code: string;
    detail: string;
    rule?: string;
  };
  /** The problem `POST /api/applications/prepare` returns. */
  readonly prepareRefusal?: {
    status: number;
    code: string;
    detail: string;
    rule?: string;
  };
  readonly prepared?: Array<{ applicationId: string }>;
}

export function jobHandlers(options: JobHandlerOptions = {}) {
  const pages = options.pages ?? [jobList([jobSummary({ id: "example-job" })])];
  const listQueries = options.listQueries;
  const writes = options.writes;
  let served = 0;

  const handlers = [
    http.get("/api/jobs", ({ request }) => {
      const url = new URL(request.url);
      listQueries?.push(url.search);
      // The cursor is opaque and the fixture's cursors are not numbers,
      // so the page is served by request order rather than by parsing
      // it: a test can choose any cursor value it likes.
      const page = pages[served] ?? jobList([]);
      served += 1;
      return HttpResponse.json(page);
    }),
  ];

  for (const [id, detail] of Object.entries(options.details ?? {})) {
    handlers.push(
      http.get(`/api/jobs/${id}`, () => HttpResponse.json(detail)),
      http.post(`/api/jobs/${id}/shortlist`, () => {
        writes?.push(`POST /api/jobs/${id}/shortlist`);
        if (options.shortlistRefusal) {
          return problem(
            options.shortlistRefusal.status,
            options.shortlistRefusal.code,
            options.shortlistRefusal.detail,
            options.shortlistRefusal.rule
              ? { rule: options.shortlistRefusal.rule }
              : undefined,
          );
        }
        return HttpResponse.json({
          job_id: id,
          status: "SHORTLISTED",
          shortlisted: true,
        });
      }),
      http.delete(`/api/jobs/${id}/shortlist`, () => {
        writes?.push(`DELETE /api/jobs/${id}/shortlist`);
        return HttpResponse.json({ job_id: id, status: "SCORED", shortlisted: false });
      }),
    );
  }

  handlers.push(
    http.post("/api/applications/prepare", async ({ request }) => {
      const body = (await request.json()) as { job_id: string };
      writes?.push(`POST /api/applications/prepare ${body.job_id}`);
      if (options.prepareRefusal) {
        return problem(
          options.prepareRefusal.status,
          options.prepareRefusal.code,
          options.prepareRefusal.detail,
          options.prepareRefusal.rule ? { rule: options.prepareRefusal.rule } : undefined,
        );
      }
      options.prepared?.push({ applicationId: "app-new" });
      return HttpResponse.json({
        application_id: "app-new",
        status: "PREPARING",
        mode: "PREPARE_ONLY",
        opened_browser: false,
        plan: {
          job_id: body.job_id,
          application_id: "app-new",
          resume_id: "resume-1",
          mode: "PREPARE_ONLY",
          complexity: 2,
          warnings: [],
          fields: [],
        },
      });
    }),
  );

  return handlers;
}
