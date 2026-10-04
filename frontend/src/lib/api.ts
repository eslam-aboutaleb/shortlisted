/**
 * Typed API client.
 *
 * `ApiProblem` mirrors the RFC 7807 body the backend returns. Every error
 * surfaced to the UI is one of these, so a component never parses an error
 * string and a blocked action can explain itself with its `rule`.
 */

export const API_BASE = "/api";

export interface ProblemBody {
  type: string;
  title: string;
  status: number;
  code: string;
  detail: string;
  trace_id?: string;
  rule?: string;
  prompt?: string;
  errors?: Array<{ field: string; message: string; type: string }>;
}

/** A failed request, carrying everything the backend chose to disclose. */
export class ApiProblem extends Error {
  readonly status: number;
  readonly code: string;
  readonly traceId?: string;
  readonly rule?: string;
  readonly prompt?: string;
  readonly fieldErrors: Record<string, string>;

  constructor(body: ProblemBody) {
    super(body.detail || body.title || `HTTP ${body.status}`);
    this.name = "ApiProblem";
    this.status = body.status;
    this.code = body.code;
    this.traceId = body.trace_id;
    this.rule = body.rule;
    this.prompt = body.prompt;
    this.fieldErrors = Object.fromEntries(
      (body.errors ?? []).map((e) => [e.field, e.message]),
    );
  }

  /** Waiting on the candidate: OTP, CAPTCHA, approval, unknown question. */
  get needsUserAction(): boolean {
    return this.code === "needs_user_action";
  }

  /** Refused by policy. The UI should name the rule, not apologise generically. */
  get isBlocked(): boolean {
    return this.code === "blocked";
  }

  get isNotImplemented(): boolean {
    return this.code === "not_implemented";
  }
}

export class NetworkError extends Error {
  constructor(message = "The API is unreachable.", options?: ErrorOptions) {
    super(message, options);
    this.name = "NetworkError";
  }
}

let apiToken = "";

export function setApiToken(token: string): void {
  apiToken = token;
}

function headers(extra?: Record<string, string>): Record<string, string> {
  const base: Record<string, string> = { Accept: "application/json" };
  if (apiToken) base["X-API-Token"] = apiToken;
  return { ...base, ...extra };
}

/**
 * Headers for a JSON request, including the API token
 * when one has been set via `setApiToken`. Feature
 * clients that build their own requests (for example an
 * `XMLHttpRequest` upload) must use these, or every
 * call fails on a token-protected backend.
 */
export function jsonHeaders(extra?: Record<string, string>): Record<string, string> {
  return headers(extra);
}

async function toProblem(response: Response): Promise<ApiProblem> {
  let body: ProblemBody;
  try {
    body = (await response.json()) as ProblemBody;
  } catch {
    body = {
      type: "about:blank",
      title: "Unexpected response",
      status: response.status,
      code: `http_${response.status}`,
      detail: `The server returned ${response.status} with a non-JSON body.`,
    };
  }
  return new ApiProblem(body);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: headers(init?.headers as Record<string, string> | undefined),
    });
  } catch (cause) {
    // The browser's own message ("Failed to fetch") is
    // neither user-friendly nor stable across browsers,
    // so the UI always names the network problem; the
    // original error is kept as the cause for debugging.
    throw new NetworkError(undefined, { cause });
  }
  if (!response.ok) throw await toProblem(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const api = {
  health: () => request<HealthResponse>("/health"),
  readiness: () => request<ReadinessResponse>("/health/ready"),
  listJobs: (params?: Record<string, string>) =>
    request<unknown>(`/jobs${query(params)}`),
  listApplications: (params?: Record<string, string>) =>
    request<ApplicationListResponse>(`/applications${query(params)}`),
  getApplication: (applicationId: string) =>
    request<StartResponse>(`/applications/${applicationId}`),
  startApplication: (applicationId: string) =>
    request<StartResponse>(`/applications/${applicationId}/start`, {
      method: "POST",
    }),
  pauseApplication: (applicationId: string) =>
    request<PausePayload>(`/applications/${applicationId}/pause`, {
      method: "POST",
    }),
  resumeApplication: (applicationId: string, body: ResumeRequest) =>
    request<StartResponse>(`/applications/${applicationId}/resume`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listAnswers: (applicationId: string) =>
    request<AnswersResponse>(`/applications/${applicationId}/answers`),
  putAnswers: (applicationId: string, answers: Record<string, string>) =>
    request<AnswersResponse>(`/applications/${applicationId}/answers`, {
      method: "PUT",
      body: JSON.stringify({ answers }),
    }),
  patchAnswer: (applicationId: string, answerId: string, value: string) =>
    request<AnswerPayload>(`/applications/${applicationId}/answers/${answerId}`, {
      method: "PATCH",
      body: JSON.stringify({ value }),
    }),
  approveApplication: (applicationId: string, decision: ApproveRequest) =>
    request<ApproveResponse>(`/applications/${applicationId}/approve`, {
      method: "POST",
      body: JSON.stringify(decision),
    }),
  submitApplication: (applicationId: string, body: SubmitRequest) =>
    request<SubmitResponse>(`/applications/${applicationId}/submit`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getScreenshot: (applicationId: string) =>
    request<ScreenshotResponse>(`/applications/${applicationId}/screenshot`),
  dashboardSummary: () => request<unknown>("/dashboard/summary"),
  updateSettings: (body: unknown) =>
    request<unknown>("/settings", { method: "PUT", body: JSON.stringify(body) }),
  getProfile: () => request<CandidateProfile>("/profile"),
  listCareerFacts: () => request<CareerFact[]>("/profile/facts"),
  listResumes: () => request<ResumeSummary[]>("/resumes"),
  createResumeVersion: (resumeId: string, label: string) =>
    request<ResumeSummary>(`/resumes/${resumeId}/versions`, {
      method: "POST",
      body: JSON.stringify({ label }),
    }),
  renderResumePdf: (resumeId: string) =>
    request<Blob>(`/resumes/${resumeId}/pdf`, { method: "POST" }),
  getAnswerBank: () => request<AnswerBankResponse>("/answer-bank"),
  patchAnswerBankAnswer: (answerId: string, body: unknown) =>
    request<unknown>(`/answer-bank/${answerId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteAnswerBankAnswer: (answerId: string) =>
    request<unknown>(`/answer-bank/${answerId}`, { method: "DELETE" }),
};

function query(params?: Record<string, string>): string {
  if (!params) return "";
  const search = new URLSearchParams(params).toString();
  return search ? `?${search}` : "";
}

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  environment: string;
  time: string;
}

export interface DependencyHealth {
  name: string;
  healthy: boolean;
  latency_ms?: number | null;
  detail?: string | null;
}

export interface ReadinessResponse {
  status: string;
  dependencies: DependencyHealth[];
  checked_at: string;
}

/* -------------------------------------------------------------------------- */
/* Applications (Plan 09)                                                     */
/* -------------------------------------------------------------------------- */

/**
 * The closed origin vocabulary of the review screen (spec §26).
 * `PROFILE` and `CV_FACT` are read from the candidate's own
 * documents, `GENERATED_FROM_CV_AND_JD` is written from them,
 * `USER_PROVIDED` is typed by the candidate, and `NEEDS_USER`
 * is a decision only the candidate can make.
 */
export type FieldOrigin =
  | "PROFILE"
  | "CV_FACT"
  | "GENERATED_FROM_CV_AND_JD"
  | "USER_PROVIDED"
  | "NEEDS_USER";

/** One planned field, as the review screen renders it. */
export interface FieldPayload {
  field_id: string;
  label: string;
  kind: string;
  required: boolean;
  category: string;
  answer: string;
  origin: FieldOrigin;
  confidence: number;
  evidence_ids: string[];
  resume_id: string | null;
  options: string[];
  step_index: number;
  section: string | null;
  note: string | null;
}

/** A reviewable plan. */
export interface PlanPayload {
  job_id: string;
  application_id: string | null;
  resume_id: string | null;
  mode: string;
  complexity: number | null;
  warnings: string[];
  fields: FieldPayload[];
}

/** One application in a list. */
export interface ApplicationSummary {
  id: string;
  job_id: string;
  status: string;
  mode: string;
  attempt: number;
  created_at: string;
  updated_at: string;
  blocked_reason: string | null;
}

export interface ApplicationListResponse {
  items: ApplicationSummary[];
  next_cursor: string | null;
  has_more: boolean;
}

/** A run stopped for the candidate, with everything needed to resume. */
export interface PausePayload {
  kind: string;
  reason: string;
  prompt: string;
  resume_token: string;
  step_index: number;
  url: string;
  context: Record<string, unknown>;
}

/** The run's state: the plan, the checkpoint, and any pause. */
export interface StartResponse {
  application_id: string;
  status: string;
  mode: string;
  plan: PlanPayload;
  checkpoint: Record<string, unknown> | null;
  pause: PausePayload | null;
  steps_filled: number[];
  fields_filled: string[];
  attachments: string[];
  screenshots: string[];
}

/** One persisted answer. */
export interface AnswerPayload {
  id: string;
  field_id: string;
  question_text: string;
  value: string | null;
  origin: string;
  needs_user_input: boolean;
  edited_by_user: boolean;
}

export interface AnswersResponse {
  application_id: string;
  answers: AnswerPayload[];
}

/** What the candidate supplied for a pause. */
export interface ResumeRequest {
  token: string;
  answers: Record<string, string>;
  credential_ref: string | null;
}

/** The human's decision about a reviewed application. */
export interface ApproveRequest {
  approved: boolean;
  eeo_legal: string;
  notes: string;
}

export interface ApproveResponse {
  application_id: string;
  approved: boolean;
  eeo_legal: string;
}

/** The submit call: the decision travels with it. */
export interface SubmitRequest {
  approval: ApproveRequest | null;
  resume_id: string | null;
}

/** The proof a vendor received the application. */
export interface SubmissionConfirmation {
  url: string;
  captured_at: string;
  text: string;
  screenshot: string;
}

export interface SubmitResponse {
  application_id: string;
  status: string;
  submitted: boolean;
  duplicate: boolean;
  confirmation: SubmissionConfirmation | null;
}

export interface ScreenshotResponse {
  application_id: string;
  screenshot: string | null;
  expires_at: string | null;
}

/* -------------------------------------------------------------------------- */
/* Profile & career facts                                                     */
/* -------------------------------------------------------------------------- */

export interface EvidenceSpan {
  source_id: string;
  source_kind: string;
  start: number;
  end: number;
  excerpt: string;
  section: string | null;
}

export interface CareerFact {
  id: string;
  category: string;
  title: string;
  organization: string | null;
  description: string | null;
  started_on: string | null;
  ended_on: string | null;
  months_duration: number | null;
  origin: string;
  confidence: number;
  allowed_for_application: boolean;
  is_current: boolean;
  evidence: EvidenceSpan[];
}

export interface CandidateProfile {
  full_name: string;
  email: string;
  phone: string | null;
  location_city: string | null;
  location_country: string | null;
  headline: string | null;
  summary: string | null;
  links: string[];
  original_resume_id: string | null;
  extracted_at: string | null;
}

/* -------------------------------------------------------------------------- */
/* Resumes                                                                    */
/* -------------------------------------------------------------------------- */

export interface ResumeSummary {
  id: string;
  label: string;
  kind: string;
  filename: string;
  content_hash: string;
  size_bytes: number;
  is_scanned: boolean;
  page_count: number | null;
}

export interface ResumeUploadResponse {
  id: string;
  filename: string;
  content_type: string;
  content_hash: string;
  size_bytes: number;
  is_scanned: boolean;
  page_count: number | null;
  warnings: string[];
  already_stored: boolean;
}

/* -------------------------------------------------------------------------- */
/* Answer bank (spec §32)                                                     */
/* -------------------------------------------------------------------------- */

export interface BankedAnswer {
  id: string;
  canonical_question: string;
  category: string;
  answer: string;
  approved: boolean;
  needs_adaptation: boolean;
  source_application_id: string | null;
  company: string | null;
  variants: string[];
}

export interface AnswerBankResponse {
  answers: BankedAnswer[];
}
