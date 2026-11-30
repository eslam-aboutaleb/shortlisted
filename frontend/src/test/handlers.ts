/**
 * Shared MSW handler definitions.
 *
 * Environment-agnostic: the same handlers back the Node
 * server (vitest) and the browser worker (Playwright e2e,
 * isolated to the dedicated E2E dev target, then opted in
 * via `localStorage["job-agent.msw"]`). They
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

import type {
  DiscoveryRunSummary,
  ResponseAnalytics,
  ResumeReplacement,
  SessionResponse,
  WeeklyOutcome,
} from "@/lib/api";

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

/** The session the default local-single-user deployment reports. */
export const SESSION = {
  mode: "local_single_user",
  required: false,
  authenticated: false,
  candidate_id: null,
  display_name: null,
} as const;

/** A session body, with any field a test needs to steer away from the default. */
export function session(overrides: Partial<SessionResponse> = {}): SessionResponse {
  return { ...SESSION, ...overrides };
}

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
  limits: { discover: 50, shortlist: 25, prepare: 10, submit: 5, overfetch_factor: 1 },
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

/**
 * A job with a stated salary and a fit analysis.
 *
 * `original: 0` is the backend's own convention, not a missing
 * value: the amount as the posting wrote it, before normalisation.
 * The value the UI shows is `min`/`max`.
 */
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
    original: {
      min: { amount: "90000", currency: "USD" },
      max: { amount: "110000", currency: "USD" },
      currency: "USD",
      period: "YEARLY",
      raw_text: "$90k–$110k",
    },
    normalized: {
      annual: {
        min: { amount: "90000", currency: "USD" },
        max: { amount: "110000", currency: "USD" },
      },
      monthly: {
        min: { amount: "7500", currency: "USD" },
        max: { amount: "9166", currency: "USD" },
      },
    },
    converted: { egp: null, usd: null },
    bonus: null,
    equity_raw: null,
    state: "SALARY_KNOWN",
  },
  fit_score: 82,
  fit_weighted_score: 0.86,
  strengths: ["Python", "PostgreSQL"],
  gaps: ["Kubernetes"],
};

/**
 * A posting that states no salary and has never been scored.
 *
 * Both nulls are the point of this fixture: `salary: null` is a
 * posting that never said what it pays, and `fit_score: null` is a
 * posting no analysis has run against. Either rendered as 0 would be
 * a claim the fixture does not make, so the e2e baselines show the
 * "not stated" / "not scored yet" rendering rather than a zero.
 */
const JOB_SUMMARY_UNSTATED = {
  ...JOB_SUMMARY,
  title: "Platform Engineer",
  company: "Quiet Harbor",
  url: "https://boards.example.test/jobs/quiet-harbor",
  status: "DISCOVERED",
  remote_type: "HYBRID",
  seniority: "MID",
  location: ["Berlin, Germany"],
  tags: ["terraform"],
  apply_url: null,
  easy_apply: false,
  salary: null,
  fit_score: null,
  fit_weighted_score: null,
  strengths: [],
  gaps: [],
};

const JOB_SUMMARIES = [
  { id: "example-job", ...JOB_SUMMARY },
  { id: "quiet-harbor", ...JOB_SUMMARY_UNSTATED },
];

/**
 * The funnel skeleton (spec §55).
 *
 * `filtered` is the stage the schema cannot measure: the discovery
 * pipeline persists no rejected posting, so `jobs.status = REJECTED`
 * is empty by construction. It ships as `count: null` with
 * `supported: false`, which is why the UI must never print a 0 for
 * it — a zero there would be a measurement nobody took.
 */
const FUNNEL = {
  stages: [
    {
      stage: "discovered",
      entity: "jobs",
      statuses: ["DISCOVERED"],
      count: 12,
      supported: true,
    },
    {
      stage: "normalized",
      entity: "jobs",
      statuses: ["NORMALIZED"],
      count: 9,
      supported: true,
    },
    {
      stage: "filtered",
      entity: "jobs",
      statuses: ["REJECTED"],
      count: null,
      supported: false,
      note: "no row holds a filtered-out posting: the discovery pipeline publishes a job.filtered event and records search_runs.jobs_filtered_out, but it persists only the shortlist, so jobs.status = REJECTED is empty by construction. This is unmeasured, not zero.",
    },
    { stage: "scored", entity: "jobs", statuses: ["SCORED"], count: 7, supported: true },
    {
      stage: "shortlisted",
      entity: "jobs",
      statuses: ["SHORTLISTED"],
      count: 3,
      supported: true,
    },
    {
      stage: "ready",
      entity: "applications",
      statuses: ["READY_FOR_REVIEW"],
      count: 1,
      supported: true,
    },
    {
      stage: "applied",
      entity: "applications",
      statuses: ["SUBMITTED"],
      count: 4,
      supported: true,
    },
  ],
  applications_by: [
    {
      dimension: "source",
      column: "jobs.source",
      groups: [
        { key: "greenhouse", count: 2 },
        { key: "example", count: 1 },
      ],
      truncated: false,
    },
  ],
  top: 10,
};

/**
 * One ISO week bucket of `GET /api/analytics/responses`.
 *
 * `_iso_week` (`backend/app/interfaces/api/routers/analytics.py:472`)
 * labels a bucket `YYYY-Wnn` from `isocalendar()` - which sorts
 * chronologically as a string - and anchors it to its Monday, so
 * `week_start` is a real instant rather than a display string.
 *
 * Two of the three rates are `null` in every bucket for the same
 * structural reason the totals are: nothing in the schema records an
 * employer reply or an interview. They are not zeros, and
 * `unmeasured_rates` names them so the `null` is never ambiguous
 * between "nothing happened" and "nothing can be measured". The
 * rejection rate is the one measurable rate, so it is the only one
 * that carries a number here.
 */
function week(
  label: string,
  monday: string,
  applications: number,
  rejections: number,
): WeeklyOutcome {
  return {
    week: label,
    week_start: monday,
    applications,
    rejections,
    response_rate: null,
    interview_rate: null,
    rejection_rate: applications === 0 ? null : rejectionRate(applications, rejections),
    unmeasured_rates: ["response_rate", "interview_rate"],
  };
}

/**
 * The one measurable weekly rate, to the backend's six decimal places
 * and never above 1: rejections are counted out of the applications
 * that were actually submitted.
 */
function rejectionRate(applications: number, rejections: number): number {
  return Math.min(1, round(rejections / applications, 6));
}

/** Round to `places` decimals without exponent notation. */
function round(value: number, places: number): number {
  return Number(value.toFixed(places));
}

/**
 * What `GET /api/analytics/responses` reports for a candidate
 * mid-search: a handful of applications, some replies, and the two
 * honest-null cases the page has to render correctly.
 *
 * `offers` is `count: null` with `supported: false` because nothing
 * in the schema records an offer - the page must print "Not
 * measurable" there rather than a 0, which would be a measurement
 * nobody took. The same reasoning leaves `average_fit_score.value`
 * measurable here, so the page shows its real value.
 *
 * `average_salary` is the four-branch range table: USD discloses
 * both bounds, EGP only a floor, EUR only a ceiling. A posting may
 * state half a range, and half a range is a real disclosure - the
 * empty-table branch is exercised by a test override rather than by
 * the default fixture, because plan-07's partial ranges are what
 * this page most needs to keep rendering.
 */
export const RESPONSE_ANALYTICS: ResponseAnalytics = {
  outcomes: {
    applications: {
      key: "applications",
      count: 24,
      supported: true,
      statuses: ["SUBMITTED"],
    },
    responses: { key: "responses", count: 9, supported: true, statuses: ["RESPONDED"] },
    interviews: { key: "interviews", count: 4, supported: true, statuses: ["INTERVIEW"] },
    rejections: { key: "rejections", count: 6, supported: true, statuses: ["REJECTED"] },
    offers: {
      key: "offers",
      count: null,
      supported: false,
      statuses: [],
      note: "no offers have been recorded.",
    },
  },
  rates: [
    {
      name: "Response rate",
      value: 0.375,
      numerator: 9,
      denominator: 24,
      supported: true,
    },
    {
      name: "Interview rate",
      value: 0.167,
      numerator: 4,
      denominator: 24,
      supported: true,
    },
  ],
  average_fit_score: {
    column: "jobs.fit_score",
    value: 71.4,
    sample_size: 18,
    supported: true,
  },
  average_salary: {
    by_currency: [
      {
        currency: "USD",
        postings: 12,
        average_min_annual: "90000",
        average_max_annual: "120000",
      },
      {
        currency: "EGP",
        postings: 7,
        average_min_annual: "180000",
        average_max_annual: null,
      },
      {
        currency: "EUR",
        postings: 3,
        average_min_annual: null,
        average_max_annual: "85000",
      },
    ],
    sample_size: 22,
  },
  timeline: [
    week("2026-W36", "2026-08-31", 3, 1),
    week("2026-W37", "2026-09-07", 5, 2),
    week("2026-W38", "2026-09-14", 4, 1),
    week("2026-W39", "2026-09-21", 6, 3),
    week("2026-W40", "2026-09-28", 5, 2),
    week("2026-W41", "2026-10-05", 1, 0),
  ],
};

/**
 * One discovery run, as `GET /api/discovery/runs` returns it.
 *
 * `jobs_scored` is the counter the run row cannot hold for a cycle
 * this process did not execute, so it is the one that is honestly
 * nullable; the rest are written when the run finishes.
 */
export function discoveryRun(
  overrides: Partial<DiscoveryRunSummary> = {},
): DiscoveryRunSummary {
  return {
    run_id: "run-1",
    run_key: "run-key-1",
    status: "COMPLETED",
    in_progress: false,
    jobs_discovered: 12,
    jobs_deduplicated: 11,
    jobs_filtered_out: 6,
    jobs_scored: 5,
    jobs_shortlisted: 5,
    jobs_fetched_raw: 14,
    jobs_unique_live: 6,
    salary_unverified: 0,
    window_start: "2026-10-03T08:00:00Z",
    window_end: "2026-10-03T08:04:00Z",
    search_plan: {
      roles: ["Python Engineer"],
      technologies: ["PostgreSQL"],
      locations: ["Cairo"],
    },
    sources: [
      { name: "greenhouse", status: "ok", fetched_count: 9 },
      { name: "lever", status: "failed", fetched_count: 0 },
    ],
    created_at: "2026-10-03T08:00:00Z",
    updated_at: "2026-10-03T08:04:00Z",
    error: null,
    ...overrides,
  };
}

/** A UTC moment `days` before 4 October 2026, 08:00. */
function isoDaysAgo(days: number): string {
  return new Date(Date.UTC(2026, 9, 4, 8) - days * 86_400_000).toISOString();
}

/**
 * The eight runs `GET /api/discovery/runs` answers with, newest
 * first, in the order the API sends them.
 *
 * Eight is the smallest count that proves both halves of the
 * dashboard's search-activity list: a "most recent six" cap has
 * something to hide, and the line that states what it hid has both
 * numbers to name. The row count is pinned here for the same reason
 * the funnel's is - this endpoint had no handler at all before plan
 * 03, so in MSW-mode e2e the request escaped past the worker to the
 * real backend and the committed dashboard baselines encoded
 * whichever database last regenerated them.
 *
 * Each run discovers a little more than the one before it and the
 * rest of its funnel follows: one posting is a duplicate, six are
 * filtered out, and what survives is what gets scored. A test can
 * therefore name a run by what it scored, and the numbers on one
 * card agree with each other.
 */
export const DISCOVERY_RUNS = Array.from({ length: 8 }, (_, index) => {
  const discovered = 12 + 2 * index;
  const deduplicated = discovered - 1;
  const filteredOut = 6;
  return discoveryRun({
    run_id: `run-${index + 1}`,
    run_key: `run-key-${index + 1}`,
    jobs_discovered: discovered,
    jobs_deduplicated: deduplicated,
    jobs_filtered_out: filteredOut,
    jobs_scored: deduplicated - filteredOut,
    created_at: isoDaysAgo(index),
    updated_at: isoDaysAgo(index),
  });
});

const APPLICATION_SUMMARIES = [
  {
    id: "app-1",
    job_id: "example-job",
    job_title: "Senior Backend Engineer",
    company: "Example Labs",
    canonical_posting_id: "example-job",
    stage: "READY_FOR_REVIEW",
    submitted_at: null,
    next_action: "Review and submit",
    last_activity_at: "2026-10-03T09:40:00Z",
    last_activity_kind: "Status changed",
    confirmation_ref: null,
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
    job_title: "Backend Engineer",
    company: "Synthetic Systems",
    canonical_posting_id: "example-job-2",
    stage: "SUBMITTED",
    submitted_at: "2026-10-04T16:25:00Z",
    next_action: "View confirmation",
    last_activity_at: "2026-10-04T16:25:00Z",
    last_activity_kind: "Submission confirmed",
    confirmation_ref: "fixture-receipt",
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
    job_title: "Platform Engineer",
    company: "Example Labs",
    canonical_posting_id: "example-job-3",
    stage: "BLOCKED",
    submitted_at: null,
    next_action: "Resolve blocker",
    last_activity_at: "2026-10-01T10:30:00Z",
    last_activity_kind: "Status changed",
    confirmation_ref: null,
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

/**
 * One candidate-requested transition, answered from the shared
 * application's own status.
 *
 * This is the same rule the backend applies: an application already
 * in a status the event produces is answered `changed: false` rather
 * than refused, and anything else is a 422 that names the status it
 * is actually in. The reason is optional and comes back as it was
 * sent, which is what lets a test prove the button carries one.
 */
async function transition(
  event: "skip" | "fail" | "retry",
  applicationId: string,
  request: Request,
) {
  const body = (await request.json().catch(() => null)) as { reason?: string } | null;
  const summary =
    APPLICATION_SUMMARIES.find((row) => row.id === applicationId) ??
    APPLICATION_SUMMARIES[0]!;
  const status = summary.status;

  // `skip` carries no mode gate; `fail` and `retry` are refused outside
  // `REVIEW_AND_SUBMIT`, which is what the shared fixtures all use.
  if (event !== "skip" && summary.mode !== "REVIEW_AND_SUBMIT") {
    return problem(422, "permanent", illegalTransition(event, status, summary.mode));
  }
  const target = EDGE_TARGETS[event]?.[status];
  if (target === undefined && !(TARGET_STATUSES[event]?.includes(status) ?? false)) {
    return problem(422, "permanent", illegalTransition(event, status, summary.mode));
  }
  const changed = target !== undefined;
  summary.status = changed ? target : status;
  return HttpResponse.json({
    application_id: applicationId,
    status: summary.status,
    previous_status: status,
    event,
    attempt: summary.attempt,
    changed,
    reason: (body?.reason ?? "").trim(),
  });
}

/** `TRANSITIONS[current][event]` for the three hand-asked events. */
const EDGE_TARGETS: Record<string, Record<string, string>> = {
  skip: {
    DISCOVERED: "SKIPPED",
    PLANNING: "SKIPPED",
    GATHERING_CONTEXT: "SKIPPED",
    GENERATING_ANSWERS: "SKIPPED",
    VALIDATING: "SKIPPED",
    PREPARING: "SKIPPED",
    READY_FOR_REVIEW: "SKIPPED",
  },
  fail: {
    DISCOVERED: "FAILED",
    PLANNING: "FAILED",
    GATHERING_CONTEXT: "FAILED",
    GENERATING_ANSWERS: "FAILED",
    VALIDATING: "FAILED",
    PREPARING: "FAILED",
    READY_FOR_REVIEW: "FAILED",
    SUBMITTING: "FAILED",
  },
  retry: {
    SUBMITTING: "READY_FOR_REVIEW",
    FAILED: "DISCOVERED",
    BLOCKED: "DISCOVERED",
    SKIPPED: "DISCOVERED",
    USER_DECLINED: "DISCOVERED",
  },
};

/** Every status each event can produce; sitting in one is `changed: false`. */
const TARGET_STATUSES: Record<string, string[]> = {
  skip: ["SKIPPED"],
  fail: ["FAILED"],
  retry: ["DISCOVERED", "READY_FOR_REVIEW"],
};

/** The refusal, in the state machine's and the mode gate's wording. */
function illegalTransition(event: string, status: string, mode: string) {
  return event === "skip"
    ? `illegal transition for application: cannot apply ${event} while in ${status}`
    : `submission is not permitted in ${mode} mode: cannot apply ${event} while in ${status}`;
}

/**
 * The stored document `GET /api/resumes/{id}/file` answers with.
 *
 * Real bytes rather than a placeholder, because the page hands the
 * body straight to `URL.createObjectURL`: it is opened, never parsed,
 * so the payload only has to be something a browser can display in a
 * tab. `content-disposition: inline` is the contract's, not decoration.
 */
const RESUME_FILE_BYTES = new Blob(["%PDF-1.4 fixture document"], {
  type: "application/pdf",
});

/**
 * The stored summary a successful replace answers with.
 *
 * The id rides along from the path, so the row the candidate replaced
 * is the row the re-read reports. The uploaded name is echoed where
 * the platform lets the handler read it: jsdom's `XMLHttpRequest`
 * does not set the multipart content type, so the body is unreadable
 * there and the fixed fallback stands in (see `onboarding.test.tsx`).
 */
async function replacedResume(
  resumeId: string,
  request: Request,
): Promise<ResumeReplacement> {
  const form = await request.formData().catch(() => null);
  const uploaded = form?.get("file");
  const filename = uploaded instanceof File ? uploaded.name : "replacement.pdf";
  return {
    id: resumeId,
    label: filename,
    kind: "original",
    filename,
    content_hash: "e2e-fixture-replaced-hash",
    size_bytes: RESUME_FILE_BYTES.size,
    is_scanned: false,
    page_count: 2,
    // The summary the endpoint answers with now: what the parser noticed,
    // and whether the bytes were already there. Both are empty and false
    // here, because this fixture stands for the ordinary replacement.
    warnings: [],
    already_stored: false,
  };
}

export const handlers = [
  http.get("/api/budgets/llm", () =>
    HttpResponse.json({
      currency: "USD",
      spent: "0",
      reserved: "0",
      daily_limit: "10.00",
      remaining: "10.00",
      next_reset: "2026-10-27T00:00:00Z",
      unknown_charges: 0,
      denials: [],
    }),
  ),
  http.get("/api/ats/capabilities", () =>
    HttpResponse.json({
      scope: "synthetic-fixtures-only",
      providers: ["greenhouse", "lever", "ashby", "workday"].map((provider) => ({
        provider,
        fixture_cases_passed: 0,
        fixture_cases_total: 10,
        fixture_verified: false,
        live_portal_verification: "NOT_MEASURED",
        limitations: [],
      })),
    }),
  ),
  http.get("/api/automation/capabilities", () =>
    HttpResponse.json({
      supports_unattended_submission: false,
      policy_revision: 1,
      modes: [
        "DISCOVER_ONLY",
        "PREPARE_ONLY",
        "REVIEW_EACH",
        "BATCH_CONFIRMED",
        "AUTO_APPLY_ELIGIBLE",
      ].map((mode) => ({
        mode,
        available: ["DISCOVER_ONLY", "PREPARE_ONLY", "REVIEW_EACH"].includes(mode),
        batch_available: ["PREPARE_ONLY", "REVIEW_EACH"].includes(mode),
        reason: ["BATCH_CONFIRMED", "AUTO_APPLY_ELIGIBLE"].includes(mode)
          ? "Automated employer submission is not supported. Review each application."
          : null,
        required_setup: [],
      })),
    }),
  ),
  http.get("/api/auth/session", () => HttpResponse.json(session())),

  http.post("/api/auth/login", async ({ request }) => {
    if (scenario(request) === "login-refused") {
      return problem(
        401,
        "authentication_required",
        "Those credentials were not recognised.",
      );
    }
    const body = (await request.json()) as { email?: string; password?: string };
    return HttpResponse.json(
      session({
        required: true,
        authenticated: true,
        // The token travels once, in this body, and is only ever stored by
        // the client: a session read never returns it again.
        token: "test-session-token",
        candidate_id: "user-1",
        display_name: body.email ?? "Candidate",
      }),
    );
  }),

  http.post("/api/auth/logout", () => new HttpResponse(null, { status: 204 })),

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

  // The selection screen's read. Every other page these baselines
  // record against is mocked; this one was not, so the list came from
  // the developer's live Postgres - a database whose contents change
  // every time a test run uploads a resume, and a visual baseline is
  // a picture of whatever was there when the shutter fired. The kinds
  // are lower-case because that is what the API returns
  // (`ResumeKind`'s values, via `routers/resumes.py:_summary`); the
  // page's upper-case `KIND_LABELS` are a separate, pre-existing gap.
  http.get("/api/resumes", () =>
    HttpResponse.json([
      {
        id: "resume-original",
        label: "Eslam_CV_AI_Fullstack_GenAI-2.docx.pdf",
        kind: "original",
        filename: "Eslam_CV_AI_Fullstack_GenAI-2.docx.pdf",
        content_hash: "e2e-fixture-original-hash",
        size_bytes: 124379,
        is_scanned: false,
        page_count: 2,
      },
      {
        id: "resume-tailored-1",
        label: "Tailored for Example Labs",
        kind: "tailored",
        filename: "Eslam_CV_AI_Fullstack_GenAI-2.docx.pdf",
        content_hash: "e2e-fixture-tailored-hash",
        size_bytes: 118904,
        is_scanned: false,
        page_count: 2,
      },
    ]),
  ),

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

  // The three resume-management calls the Resumes page makes: the
  // stored document, the replace that swaps it, and the delete that
  // removes it. Both refusals are the backend's own, in its own
  // words: a resume with derived versions can be neither replaced nor
  // deleted until those are gone (409), and a file the store cannot
  // take is refused before anything is written (422 unsupported or
  // empty, 413 over the cap). The detail is what the page shows, so
  // it says what the candidate has to do next.
  http.get("/api/resumes/:resumeId/file", ({ request, params }) => {
    if (scenario(request) === "resume-file-missing") {
      return problem(
        404,
        "not_found",
        `No resume with id ${String(params.resumeId)} belongs to you.`,
      );
    }
    return new HttpResponse(RESUME_FILE_BYTES, {
      headers: {
        "content-type": "application/pdf",
        "content-disposition": "inline",
      },
    });
  }),

  http.put("/api/resumes/:resumeId", async ({ request, params }) => {
    switch (scenario(request)) {
      case "resume-replace-unsupported":
        return problem(422, "permanent", "Only PDF, DOC and DOCX files can be stored.");
      case "resume-replace-too-large":
        return problem(
          413,
          "permanent",
          "The file is larger than the upload size limit.",
        );
      case "resume-replace-blocked":
        return problem(
          409,
          "permanent",
          "This resume has versions made from it, or another resume already holds those bytes. Delete those versions first.",
        );
      default:
        return HttpResponse.json(await replacedResume(String(params.resumeId), request));
    }
  }),

  http.delete("/api/resumes/:resumeId", ({ request, params }) => {
    if (scenario(request) === "resume-delete-blocked") {
      return problem(
        409,
        "permanent",
        `Resume ${String(params.resumeId)} has versions made from it. Delete those first.`,
      );
    }
    return new HttpResponse(null, { status: 204 });
  }),

  // The onboarding preflight's source check: one operational
  // provider, the answer a deployment with a configured source
  // gives. The connections suite's own fixtures cover the empty
  // and disabled states; this one keeps the wizard's preflight
  // deterministic.
  http.get("/api/connections/search/providers", () =>
    HttpResponse.json([
      {
        service_type: "search",
        provider_id: "remoteok",
        supported: true,
        configured: true,
        enabled: true,
        authorized: true,
        reason: null,
        declared_scopes: ["search"],
        allowed_scopes: ["search"],
        revision: 1,
        test_only: false,
        configuration_mode: "none",
        healthy: true,
        operational: true,
      },
    ]),
  ),

  http.get("/api/standing-facts", () => HttpResponse.json({ slots: [], other: [] })),
  http.get("/api/profile", () => HttpResponse.json(PROFILE)),
  http.get("/api/profile/facts", () => HttpResponse.json([])),

  http.get("/api/settings", () => HttpResponse.json(SETTINGS)),

  http.patch("/api/settings", async ({ request }) => {
    const mode = scenario(request);
    // Both refusal scenarios are answered by both write verbs: the
    // settings page patches, the onboarding wizard puts, and a scenario
    // that only failed on one of them would let the other write
    // silently succeed in an e2e run that meant to test the refusal.
    if (mode === "settings-500") {
      return problem(500, "internal_error", "Your preferences could not be saved.", {
        trace_id: "e2e-trace-settings-500",
      });
    }
    if (mode === "settings-409") {
      return problem(
        409,
        "version_conflict",
        "The stored preferences moved on since you read them.",
        { trace_id: "e2e-trace-settings-409" },
      );
    }
    const body = (await request.json()) as Record<string, unknown>;
    return HttpResponse.json({ ...SETTINGS, ...body, version: 2 });
  }),

  http.put("/api/settings", async ({ request }) => {
    if (scenario(request) === "settings-500") {
      return problem(500, "internal_error", "Your preferences could not be saved.", {
        trace_id: "e2e-trace-settings-500",
      });
    }
    const body = (await request.json()) as Record<string, unknown>;
    return HttpResponse.json({ ...body, version: 2 });
  }),

  http.post("/api/search", async ({ request }) => {
    if (scenario(request) === "search-blocked") {
      return problem(403, "blocked", "A discovery run is already in progress.", {
        rule: "search.already_running",
      });
    }
    const body = (await request.json()) as { idempotency_key: string };
    return HttpResponse.json({
      run_id: "run-1",
      run_key: body.idempotency_key,
      status: "QUEUED",
      replayed: false,
    });
  }),

  http.get("/api/work-items", () =>
    HttpResponse.json({ items: [], open_count: 0, has_more: false, next_cursor: null }),
  ),
  http.get("/api/jobs", ({ request }) => {
    const url = new URL(request.url);
    const status = url.searchParams.get("status");
    const source = url.searchParams.get("source");
    const needle = url.searchParams.get("search")?.toLowerCase() ?? "";
    const items = JOB_SUMMARIES.filter((job) => {
      if (status && job.status !== status) return false;
      if (source && job.source !== source) return false;
      if (needle && !`${job.title} ${job.company}`.toLowerCase().includes(needle))
        return false;
      return true;
    });
    return HttpResponse.json({ items, next_cursor: null, has_more: false });
  }),

  http.get("/api/jobs/:jobId", ({ params }) => {
    const id = String(params.jobId);
    const base = JOB_SUMMARIES.find((job) => job.id === id);
    if (!base) {
      return problem(404, "not_found", `No job with id ${id} belongs to you.`);
    }
    return HttpResponse.json({
      ...base,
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
    });
  }),

  http.post("/api/jobs/:jobId/shortlist", ({ params }) =>
    HttpResponse.json({
      job_id: String(params.jobId),
      status: "SHORTLISTED",
      shortlisted: true,
    }),
  ),

  http.delete("/api/jobs/:jobId/shortlist", ({ params }) =>
    HttpResponse.json({
      job_id: String(params.jobId),
      status: "SCORED",
      shortlisted: false,
    }),
  ),

  http.get("/api/analytics/funnel", () => HttpResponse.json(FUNNEL)),

  http.get("/api/analytics/responses", () => HttpResponse.json(RESPONSE_ANALYTICS)),

  http.get("/api/discovery/runs", () => HttpResponse.json({ items: DISCOVERY_RUNS })),

  http.get("/api/applications", ({ request }) => {
    const params = new URL(request.url).searchParams;
    return HttpResponse.json({
      items: APPLICATION_SUMMARIES.filter(
        (item) =>
          (!params.get("status") || item.stage === params.get("status")) &&
          (!params.get("job_id") || item.job_id === params.get("job_id")),
      ),
      has_more: false,
      next_cursor: null,
      count_available: false,
    });
  }),

  http.get("/api/applications/:applicationId/confirmation", () =>
    HttpResponse.json({
      text: "Synthetic employer confirmed receipt",
      url: "https://fixture.test/thanks",
      captured_at: "2026-10-04T16:25:00Z",
      screenshot: "fixture-receipt",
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

  // Skip, fail and retry. `app-1` is the review-ready fixture, so the
  // table's answer from it is a real move for all three: skip and fail
  // end the run, while a retry is answered `changed: false` because
  // the application is already `READY_FOR_REVIEW` - the status a retry
  // out of `SUBMITTING` would produce. `app-3` is BLOCKED, so retrying
  // it really does put it back in the queue.
  http.post("/api/applications/:applicationId/skip", ({ params, request }) =>
    transition("skip", String(params.applicationId), request),
  ),
  http.post("/api/applications/:applicationId/fail", ({ params, request }) =>
    transition("fail", String(params.applicationId), request),
  ),
  http.post("/api/applications/:applicationId/retry", ({ params, request }) =>
    transition("retry", String(params.applicationId), request),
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
