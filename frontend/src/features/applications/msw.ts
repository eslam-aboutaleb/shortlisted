/**
 * MSW fixtures and handlers for the application
 * endpoints, plus the profile/resumes endpoints the
 * application pages read.
 *
 * The shared handler set (`src/test/handlers.ts`) declares
 * these paths as 501 scaffolds; every test file in this
 * feature overrides them with `server.use(...)`, the same
 * pattern the onboarding wizard's tests use. The fixtures
 * mirror the API's own response models field for field, so
 * a test that steers a scenario is steering the real
 * contract, not a parallel one.
 */

import { http, HttpResponse } from "msw";

import type {
  AnswerPayload,
  AnswersResponse,
  ApplicationListResponse,
  ApplicationSummary,
  CareerFact,
  CandidateProfile,
  FieldPayload,
  JobDetail,
  JobSalary,
  PlanPayload,
  ResumeSummary,
  StartResponse,
  SubmitResponse,
  TransitionEvent,
  TransitionResponse,
} from "@/lib/api";

/** The fixture CV's profile. */
export const PROFILE: CandidateProfile = {
  full_name: "Ada Lovelace",
  email: "ada@example.com",
  phone: "+20 100 000 0000",
  location_city: "Cairo",
  location_country: "Egypt",
  headline: "Backend Engineer",
  summary: "Builds distributed systems.",
  links: ["https://example.com/ada"],
  original_resume_id: "resume-1",
  extracted_at: "2026-10-03T10:00:00Z",
};

/** Career facts, each with the evidence span it came from. */
export const CAREER_FACTS: CareerFact[] = [
  {
    id: "fact-python",
    category: "employment",
    title: "Backend Engineer",
    organization: "Example Inc",
    description: "Owned the payments pipeline in Python/FastAPI.",
    started_on: "2021-01-01",
    ended_on: null,
    months_duration: 69,
    origin: "resume",
    confidence: 0.97,
    allowed_for_application: true,
    is_current: true,
    evidence: [
      {
        source_id: "resume-1",
        source_kind: "resume",
        start: 0,
        end: 40,
        excerpt: "Python/FastAPI experience",
        section: "Experience",
      },
    ],
  },
  {
    id: "fact-rag",
    category: "project",
    title: "RAG project",
    organization: null,
    description: "Retrieval-augmented generation over a document corpus.",
    started_on: "2025-02-01",
    ended_on: "2025-05-01",
    months_duration: 3,
    origin: "resume",
    confidence: 0.91,
    allowed_for_application: true,
    is_current: false,
    evidence: [
      {
        source_id: "resume-1",
        source_kind: "resume",
        start: 41,
        end: 80,
        excerpt: "RAG project",
        section: "Projects",
      },
    ],
  },
  {
    id: "fact-gcp",
    category: "skill",
    title: "GCP",
    organization: null,
    description: "Deployed services on Google Cloud Platform.",
    started_on: null,
    ended_on: null,
    months_duration: null,
    origin: "resume",
    confidence: 0.88,
    allowed_for_application: true,
    is_current: false,
    evidence: [
      {
        source_id: "resume-1",
        source_kind: "resume",
        start: 81,
        end: 120,
        excerpt: "GCP experience",
        section: "Skills",
      },
    ],
  },
];

/** The candidate's stored resumes. */
export const RESUMES: ResumeSummary[] = [
  {
    id: "resume-1",
    label: "Original CV",
    kind: "ORIGINAL",
    filename: "cv.pdf",
    content_hash: "hash-original",
    size_bytes: 1024,
    is_scanned: false,
    page_count: 2,
  },
  {
    id: "resume-2",
    label: "Backend focus",
    kind: "VARIANT",
    filename: "cv-backend.pdf",
    content_hash: "hash-variant",
    size_bytes: 1030,
    is_scanned: false,
    page_count: 2,
  },
];

/** A planned field, as the planner produces it. */
export function field(
  overrides: Partial<FieldPayload> & { field_id: string; label: string },
): FieldPayload {
  return {
    kind: "TEXT",
    required: true,
    category: "technical",
    answer: "",
    origin: "NEEDS_USER",
    confidence: 0,
    evidence_ids: [],
    resume_id: null,
    options: [],
    step_index: 0,
    section: null,
    note: null,
    draft: "",
    ...overrides,
  };
}

/** A reviewable plan for the fixture job. */
export function plan(overrides: Partial<PlanPayload> & { job_id: string }): PlanPayload {
  return {
    application_id: "app-1",
    resume_id: "resume-1",
    mode: "REVIEW_AND_SUBMIT",
    complexity: 2,
    warnings: [],
    fields: [],
    ...overrides,
  };
}

/** The application detail the review screen renders. */
export function applicationDetail(overrides: Partial<StartResponse> = {}): StartResponse {
  return {
    application_id: "app-1",
    status: "READY_FOR_REVIEW",
    mode: "REVIEW_AND_SUBMIT",
    dry_run: false,
    plan: plan({ job_id: "job-1" }),
    checkpoint: null,
    pause: null,
    steps_filled: [],
    fields_filled: [],
    attachments: ["resume-1"],
    screenshots: [],
    ...overrides,
  };
}

/** One persisted answer. */
export function answer(
  overrides: Partial<AnswerPayload> & { id: string; field_id: string },
): AnswerPayload {
  return {
    question_text: overrides.field_id,
    value: null,
    origin: "UNKNOWN",
    needs_user_input: false,
    edited_by_user: false,
    ...overrides,
  };
}

/** The persisted answers of one application. */
export function answersResponse(
  applicationId: string,
  answers: AnswerPayload[],
): AnswersResponse {
  return { application_id: applicationId, answers };
}

/** One application in the list. */
export function applicationSummary(
  overrides: Partial<ApplicationSummary> & { id: string },
): ApplicationSummary {
  return {
    job_id: "job-1",
    job_title: "Senior Backend Engineer",
    company: "Example Labs",
    canonical_posting_id: "job-1",
    stage: overrides.status ?? "READY_FOR_REVIEW",
    submitted_at: overrides.status === "SUBMITTED" ? "2026-10-04T11:30:00Z" : null,
    last_activity_at: overrides.updated_at ?? "2026-10-03T09:05:00Z",
    last_activity_kind: "Status changed",
    next_action:
      overrides.status === "SUBMITTED"
        ? "View confirmation"
        : overrides.status === "FAILED"
          ? "Review failure"
          : overrides.status === "SUBMISSION_UNCERTAIN"
            ? "Check submission"
            : "Review and submit",
    confirmation_ref: null,
    status: "READY_FOR_REVIEW",
    mode: "REVIEW_AND_SUBMIT",
    attempt: 1,
    created_at: "2026-10-03T09:00:00Z",
    updated_at: "2026-10-03T09:05:00Z",
    blocked_reason: null,
    ...overrides,
  };
}

/** One page of the candidate's applications. */
export function applicationList(items: ApplicationSummary[]): ApplicationListResponse {
  return { items, next_cursor: null, has_more: false };
}

/** A problem body, as the backend's error middleware renders it. */
export function problem(
  status: number,
  code: string,
  detail: string,
  extra?: { trace_id?: string; rule?: string; prompt?: string },
) {
  return HttpResponse.json(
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
}

/**
 * Handlers for the application endpoints, keyed by application
 * id, so a test file can serve several applications at once.
 */
export function applicationHandlers(options: {
  list?: ApplicationListResponse;
  details?: Record<string, StartResponse>;
  answers?: Record<string, AnswersResponse>;
  listStatus?: number;
}) {
  const handlers = [
    http.get("/api/applications", ({ request }) => {
      if (options.listStatus) {
        return problem(
          options.listStatus,
          "internal_error",
          "The application list failed.",
        );
      }
      const params = new URL(request.url).searchParams;
      const list = options.list ?? applicationList([]);
      return HttpResponse.json({
        ...list,
        items: list.items.filter(
          (item) =>
            (!params.get("status") ||
              (item.stage ?? item.status) === params.get("status")) &&
            (!params.get("job_id") || item.job_id === params.get("job_id")),
        ),
      });
    }),
  ];
  for (const [id, detail] of Object.entries(options.details ?? {})) {
    handlers.push(
      http.get(`/api/applications/${id}`, () => HttpResponse.json(detail)),
      http.get(`/api/applications/${id}/answers`, () =>
        HttpResponse.json(options.answers?.[id] ?? answersResponse(id, [])),
      ),
    );
  }
  return handlers;
}

/** Handlers for the profile and resumes endpoints. */
export const profileHandlers = [
  http.get("/api/profile", () => HttpResponse.json(PROFILE)),
  http.get("/api/profile/facts", () => HttpResponse.json(CAREER_FACTS)),
  http.get("/api/resumes", () => HttpResponse.json(RESUMES)),
];

/* -------------------------------------------------------------------------- */
/* Review screen (spec §41)                                                    */
/* -------------------------------------------------------------------------- */

/** One recorded request, so a test can assert the order of the calls. */
export interface RecordedRequest {
  method: string;
  path: string;
  body: unknown;
}

/* -------------------------------------------------------------------------- */
/* Skip, fail and retry                                                        */
/* -------------------------------------------------------------------------- */
//
// The transition table, mirrored from
// `backend/app/domain/application/state_machine.py`'s `TRANSITIONS` so a
// fixture answers the way the API answers rather than always saying
// "changed: true". The real table is the one that decides anything; this
// copy exists so a test can reach the API's other two answers - the
// idempotent one and the 422 - without hand-writing a status it invented.

/** `TRANSITIONS[current][event]`, for the three events a candidate asks for. */
const EDGE_TARGETS: Record<TransitionEvent, Record<string, string>> = {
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
const TARGET_STATUSES: Record<TransitionEvent, string[]> = {
  skip: ["SKIPPED"],
  fail: ["FAILED"],
  retry: ["DISCOVERED", "READY_FOR_REVIEW"],
};

/** How one endpoint may be steered away from its own answer. */
export interface TransitionSteering {
  /** A refusal, e.g. the 422 that names the mode. */
  refusal?: { status: number; code: string; detail: string; rule?: string };
  /** Any part of the `TransitionResponse` a test needs to pin. */
  response?: Partial<TransitionResponse>;
}

/** `true` when the transition ends the run and its browser with it. */
const RELEASES_RUN: Record<TransitionEvent, boolean> = {
  skip: true,
  fail: true,
  retry: false,
};

/** The parts of a detail that come from the run the browser is holding. */
type RunEvidence = Pick<
  StartResponse,
  "pause" | "steps_filled" | "fields_filled" | "attachments" | "screenshots"
>;

/**
 * What the detail reports of a run that is no longer held.
 *
 * The backend serves every one of these from the run registry entry,
 * so an entry that has been dropped leaves all five empty - which is
 * why a skipped or failed application's screenshot link stops
 * resolving and a retried one still works.
 */
const NO_RUN_HELD: RunEvidence = {
  pause: null,
  steps_filled: [],
  fields_filled: [],
  attachments: [],
  screenshots: [],
};

/** The transition table's refusal, in the state machine's own wording. */
function illegalTransition(event: TransitionEvent, status: string): string {
  return `illegal transition for application: cannot apply ${event} while in ${status}`;
}

/** The mode gate's refusal, in `assert_mode_allows_submission`'s wording. */
function wrongMode(mode: string): string {
  return `submission is not permitted in ${mode} mode; the run must be explicitly started in REVIEW_AND_SUBMIT mode`;
}

/**
 * A `TransitionResponse`, for a test that steers the answer itself.
 *
 * Defaults describe a request that moved the status from
 * `READY_FOR_REVIEW`; a test asserting the idempotent answer passes
 * `changed: false` with `previous_status` matching `status`, which is
 * what the backend sends in that case.
 */
export function transitionResponse(
  overrides: Partial<TransitionResponse> & { event: TransitionEvent },
): TransitionResponse {
  return {
    application_id: "app-1",
    status: "SKIPPED",
    previous_status: "READY_FOR_REVIEW",
    attempt: 1,
    changed: true,
    reason: "",
    ...overrides,
  };
}

/** The fixture job the review screen describes. */
export function job(overrides: Partial<JobDetail> = {}): JobDetail {
  // `SalaryPayload`, nested as the API nests it: an amount is a
  // decimal string inside a currency, because a salary sent as a
  // float can drift, and a drifted salary is a wrong salary.
  const salary: JobSalary = {
    original: {
      min: { amount: "180000", currency: "EGP" },
      max: { amount: "240000", currency: "EGP" },
      currency: "EGP",
      period: "YEARLY",
      raw_text: "180k–240k EGP per year",
    },
    normalized: {
      annual: {
        min: { amount: "180000", currency: "EGP" },
        max: { amount: "240000", currency: "EGP" },
      },
      monthly: {
        min: { amount: "15000", currency: "EGP" },
        max: { amount: "20000", currency: "EGP" },
      },
    },
    converted: { egp: null, usd: null },
    bonus: null,
    equity_raw: null,
    state: "SALARY_KNOWN",
  };
  return {
    id: "job-1",
    title: "Senior Backend Engineer",
    company: "Example Inc",
    source: "example",
    url: "https://example.com/jobs/1",
    status: "OPEN",
    remote_type: "HYBRID",
    employment_type: "FULL_TIME",
    seniority: "SENIOR",
    location: ["Cairo, Egypt"],
    tags: ["python", "fastapi"],
    posted_at: "2026-09-30T08:00:00Z",
    discovered_at: "2026-10-01T08:00:00Z",
    deadline: null,
    apply_url: "https://example.com/apply/1",
    easy_apply: true,
    salary,
    fit_score: 0.87,
    fit_weighted_score: 0.91,
    strengths: ["Python/FastAPI experience"],
    gaps: ["Kubernetes"],
    fit_dimension_scores: [],
    description_text: "Builds distributed systems.",
    requirements: ["Python", "FastAPI"],
    preferred_requirements: ["Kubernetes"],
    skills: ["python"],
    fit_model_version: "v1",
    fit_prompt_version: "v1",
    explanations: [],
    ...overrides,
  };
}

/**
 * A plan whose answers are all grounded and a resume is attached,
 * except for the two fields only the candidate may answer: the
 * salary and the work-authorization checkbox. That is the state
 * the review screen exists for.
 */
export function reviewPlan(overrides: Partial<PlanPayload> = {}): PlanPayload {
  return plan({
    job_id: "job-1",
    application_id: "app-1",
    resume_id: "resume-1",
    warnings: ["Work authorization requires confirmation."],
    fields: [
      field({
        field_id: "f-role",
        label: "Current title",
        answer: "Backend Engineer",
        origin: "CV_FACT",
        confidence: 0.97,
        evidence_ids: ["fact-python"],
      }),
      field({
        field_id: "f-why",
        label: "Why this role",
        answer: "Your payments pipeline matches this team's billing work.",
        origin: "GENERATED_FROM_CV_AND_JD",
        confidence: 0.82,
        evidence_ids: ["fact-python", "fact-rag", "fact-gcp"],
      }),
      field({
        field_id: "f-salary",
        label: "Desired salary",
        category: "salary",
        answer: "",
        origin: "NEEDS_USER",
        required: true,
      }),
      field({
        field_id: "f-auth",
        label: "Are you authorized to work in this country?",
        kind: "CHECKBOX",
        category: "work_authorization",
        answer: "",
        origin: "NEEDS_USER",
        required: true,
      }),
    ],
    ...overrides,
  });
}

/**
 * Handlers for one reviewable application, recording every
 * request so a test can assert that the approve call carries
 * the decision and that the submit call carries it again.
 */
export function reviewHandlers(options: {
  detail?: StartResponse;
  answers?: AnswersResponse;
  recorded?: RecordedRequest[];
  /** The problem a refused submit returns, or `null` to succeed. */
  submitRefusal?: { status: number; code: string; detail: string; rule?: string };
  submitResult?: Partial<SubmitResponse>;
  approveRefusal?: { status: number; code: string; detail: string };
  patchRefusal?: { status: number; code: string; detail: string };
  /** How each of skip / fail / retry answers. Omitted is the table's own. */
  transition?: Partial<Record<TransitionEvent, TransitionSteering>>;
}) {
  const detail = options.detail ?? applicationDetail({ plan: reviewPlan() });
  const recorded = options.recorded ?? [];

  // The stored answers are mutable state, not a frozen fixture: a
  // PATCH has to be visible to the next GET, or a test that edits
  // an answer and reads it back would be asserting against the
  // fixture rather than against the round trip.
  const stored: AnswerPayload[] = (
    options.answers ?? answersResponse("app-1", [])
  ).answers.map((row) => ({ ...row }));

  const rowForField = (fieldId: string) => stored.find((row) => row.field_id === fieldId);
  const answersBody = () => answersResponse("app-1", stored);

  /**
   * One transition endpoint.
   *
   * `skip` and `fail` release the run the way the backend does: the
   * entry is dropped from the registry, so the next `GET` of the detail
   * reports no live pause, no filled steps and no screenshots. A test
   * that watched a screenshot link work and then skipped is therefore
   * watching the same thing the real API does, not a fixture that kept
   * a stale array alive.
   */
  const transitionHandler =
    (event: TransitionEvent) =>
    async ({ params, request }: { params: { id?: string }; request: Request }) => {
      const body = (await request.json().catch(() => null)) as {
        reason?: string;
      } | null;
      recorded.push({
        method: "POST",
        path: `/api/applications/${String(params.id)}/${event}`,
        body,
      });

      const steering = options.transition?.[event];
      if (steering?.refusal) {
        return problem(
          steering.refusal.status,
          steering.refusal.code,
          steering.refusal.detail,
          steering.refusal.rule ? { rule: steering.refusal.rule } : undefined,
        );
      }

      const status = detail.status;
      // `skip` carries no mode gate. `fail` and `retry` are checked
      // before idempotency, exactly as `assert_mode_allows_submission`
      // runs before `_transition` short-circuits.
      if (event !== "skip" && detail.mode !== "REVIEW_AND_SUBMIT") {
        return problem(422, "permanent", wrongMode(detail.mode));
      }

      const target = EDGE_TARGETS[event][status];
      if (target === undefined && !TARGET_STATUSES[event].includes(status)) {
        return problem(422, "permanent", illegalTransition(event, status));
      }

      const changed = target !== undefined;
      const reason = (body?.reason ?? "").trim();
      detail.status = changed ? target : status;
      if (changed && RELEASES_RUN[event]) {
        Object.assign(detail, NO_RUN_HELD);
      }
      const applied: TransitionResponse = {
        application_id: String(params.id ?? detail.application_id),
        status: detail.status,
        previous_status: status,
        event,
        attempt: 1,
        changed,
        reason,
        ...steering?.response,
      };
      return HttpResponse.json(applied);
    };

  return [
    http.get("/api/jobs/:id", () => HttpResponse.json(job())),
    http.get("/api/resumes", () => HttpResponse.json(RESUMES)),
    http.get("/api/profile/facts", () => HttpResponse.json(CAREER_FACTS)),
    http.get("/api/applications/:id", () => HttpResponse.json(detail)),
    http.get("/api/applications/:id/answers", () => HttpResponse.json(answersBody())),
    http.patch("/api/applications/:id/answers/:answerId", async ({ params, request }) => {
      const body = (await request.json()) as { value: string };
      recorded.push({
        method: "PATCH",
        path: `/api/applications/${String(params.id)}/answers/${String(params.answerId)}`,
        body,
      });
      if (options.patchRefusal) {
        return problem(
          options.patchRefusal.status,
          options.patchRefusal.code,
          options.patchRefusal.detail,
        );
      }
      const answerId = String(params.answerId);
      const existing = stored.find((row) => row.id === answerId);
      // The persistence vocabulary is the backend's: a candidate
      // edit is stored as MANUAL with `edited_by_user`, and the
      // screen is what maps that onto "You".
      const updated: AnswerPayload = {
        ...(existing ?? {
          id: answerId,
          field_id: answerId,
          question_text: answerId,
          needs_user_input: false,
        }),
        value: body.value,
        origin: "MANUAL",
        edited_by_user: true,
        needs_user_input: false,
      };
      if (existing) stored[stored.indexOf(existing)] = updated;
      else stored.push(updated);
      return HttpResponse.json(updated);
    }),
    http.put("/api/applications/:id/answers", async ({ params, request }) => {
      const body = (await request.json()) as { answers: Record<string, string> };
      recorded.push({
        method: "PUT",
        path: `/api/applications/${String(params.id)}/answers`,
        body,
      });
      for (const [fieldId, value] of Object.entries(body.answers)) {
        const existing = rowForField(fieldId);
        if (existing) {
          stored[stored.indexOf(existing)] = {
            ...existing,
            value,
            origin: "MANUAL",
            edited_by_user: true,
          };
        } else {
          stored.push({
            id: `a-${fieldId}`,
            field_id: fieldId,
            question_text: fieldId,
            value,
            origin: "MANUAL",
            edited_by_user: true,
            needs_user_input: false,
          });
        }
      }
      return HttpResponse.json(answersBody());
    }),
    http.get("/api/applications/:id/submission-preview", ({ params }) =>
      HttpResponse.json({
        preview_token: "fixture-preview-v1",
        snapshot: {
          application_id: String(params.id),
          employer: "Example Labs",
          recipient: "https://boards.example.test/apply",
          posting_url: "https://boards.example.test/job",
          resume_id: "resume-1",
          resume_hash: "fixture-hash",
          resume_label: "Original CV",
          attachments: ["resume-1"],
          fields: detail.plan.fields,
          observed_fields: [],
        },
      }),
    ),
    http.post("/api/applications/:id/approve", async ({ params, request }) => {
      const body = await request.json();
      recorded.push({
        method: "POST",
        path: `/api/applications/${String(params.id)}/approve`,
        body,
      });
      if (options.approveRefusal) {
        return problem(
          options.approveRefusal.status,
          options.approveRefusal.code,
          options.approveRefusal.detail,
        );
      }
      return HttpResponse.json({
        application_id: String(params.id),
        authorization_id: "fixture-authorization",
        approved: (body as { approved: boolean }).approved,
        eeo_legal: (body as { eeo_legal: string }).eeo_legal,
      });
    }),
    http.post("/api/applications/:id/submit", async ({ params, request }) => {
      const body = await request.json();
      recorded.push({
        method: "POST",
        path: `/api/applications/${String(params.id)}/submit`,
        body,
      });
      if (options.submitRefusal) {
        return problem(
          options.submitRefusal.status,
          options.submitRefusal.code,
          options.submitRefusal.detail,
          options.submitRefusal.rule ? { rule: options.submitRefusal.rule } : undefined,
        );
      }
      return HttpResponse.json({
        application_id: String(params.id),
        status: "SUBMITTED",
        submitted: true,
        duplicate: false,
        confirmation: {
          url: "https://example.com/apply/1",
          captured_at: "2026-10-03T09:10:00Z",
          text: "Application received",
          screenshot: "https://example.com/screenshot.png",
        },
        ...options.submitResult,
      });
    }),
    http.post("/api/applications/:id/pause", async ({ params, request }) => {
      recorded.push({
        method: "POST",
        path: `/api/applications/${String(params.id)}/pause`,
        body: await request.json().catch(() => null),
      });
      return HttpResponse.json({
        kind: "MANUAL",
        reason: "USER_REQUESTED",
        prompt: "The site is requesting: OTP",
        resume_token: "token-1",
        step_index: 1,
        url: "https://example.com/apply/1",
        context: {},
      });
    }),
    http.post("/api/applications/:id/resume", async ({ params, request }) => {
      const body = await request.json();
      recorded.push({
        method: "POST",
        path: `/api/applications/${String(params.id)}/resume`,
        body,
      });
      return HttpResponse.json(detail);
    }),
    http.get("/api/applications/:id/screenshot", () =>
      HttpResponse.json({
        application_id: "app-1",
        screenshot: "https://example.com/screenshot.png",
        expires_at: "2026-10-03T10:10:00Z",
      }),
    ),
    http.post("/api/resumes/:id/pdf", () => HttpResponse.json({ rendered: true })),
    http.post("/api/applications/:id/skip", transitionHandler("skip")),
    http.post("/api/applications/:id/fail", transitionHandler("fail")),
    http.post("/api/applications/:id/retry", transitionHandler("retry")),
  ];
}
