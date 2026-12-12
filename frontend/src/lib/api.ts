/**
 * Typed API client.
 *
 * `ApiProblem` mirrors the RFC 7807 body the backend returns. Every error
 * surfaced to the UI is one of these, so a component never parses an error
 * string and a blocked action can explain itself with its `rule`.
 */

import { endSession, loadToken } from "@/lib/auth";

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

  /**
   * The credential this request carried was refused.
   *
   * Signing in again is the fix, so this is deliberately distinct from
   * `needsUserAction`: a 401 is not the candidate withholding something.
   */
  get isAuthenticationRequired(): boolean {
    return this.code === "authentication_required";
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

/**
 * The credential this client presents.
 *
 * `null` means "not read yet": the store is consulted the first time a header
 * is built rather than when this module loads, because `api.ts` and
 * `lib/auth` initialise each other and a token read while either module is
 * still being set up reads bindings that do not exist yet. Nothing can make a
 * request before it asks for a header, so the restored credential still rides
 * the very first request the app makes - the event stream included, because
 * that is opened with `fetch` and builds its headers here.
 */
let apiToken: string | null = null;

/** The credential in force, or an empty string when nobody has signed in. */
export function getApiToken(): string {
  return apiToken ?? "";
}

/** Replace the credential this client presents. */
export function setApiToken(token: string): void {
  apiToken = token;
}

function headers(extra?: Record<string, string>): Record<string, string> {
  // The one place the store is asked for a token it has not already been
  // given. See `apiToken` above for why this cannot be a module initialiser.
  apiToken ??= loadToken();
  const base: Record<string, string> = { Accept: "application/json" };
  if (apiToken) base["X-API-Token"] = apiToken;
  return { ...base, ...extra };
}

/**
 * Headers for a server-sent event stream.
 *
 * `EventSource` cannot send a header at all, which is why the stream is
 * opened with `fetch`; the token still has to travel on it, or a
 * token-protected API refuses the connection outright.
 */
export function streamHeaders(): Record<string, string> {
  return headers({ Accept: "text/event-stream" });
}

/**
 * Headers for a JSON request, including the API token
 * when one has been set via `setApiToken`. Feature
 * clients that build their own requests (for example an
 * `XMLHttpRequest` upload) must use these, or every
 * call fails on a token-protected backend.
 *
 * A string `init.body` is JSON, so it also carries
 * `Content-Type: application/json` - without it the backend
 * reads the body as an opaque scalar and refuses every write
 * with a model validation error. A `FormData` body is the
 * exception: the browser has to set that content type
 * itself, or the multipart boundary is lost.
 */
export function jsonHeaders(
  extra?: Record<string, string>,
  init?: RequestInit,
): Record<string, string> {
  const merged = headers(extra);
  if (typeof init?.body === "string" && !("Content-Type" in merged)) {
    merged["Content-Type"] = "application/json";
  }
  return merged;
}

/** The AG-UI run input message subset used by the search assistant. */
export interface AGUIRunMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
}

/** Typed events consumed from the AG-UI server-sent event stream. */
export interface AGUIEvent {
  type: string;
  messageId?: string;
  delta?: string;
  name?: string;
  value?: unknown;
  message?: string;
  code?: string;
  [key: string]: unknown;
}

/**
 * Stream one AG-UI run. This uses fetch instead of EventSource because AG-UI
 * runs are POST requests and may need the app's API token header.
 */
export async function streamAGUIRun(
  input: {
    threadId: string;
    runId: string;
    messages: AGUIRunMessage[];
  },
  onEvent: (event: AGUIEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  signal?.throwIfAborted();
  let response: Response;
  try {
    response = await fetch(`${API_BASE}/agentic/runs`, {
      method: "POST",
      headers: headers({
        Accept: "text/event-stream",
        "Content-Type": "application/json",
      }),
      body: JSON.stringify(input),
      signal,
    });
  } catch (cause) {
    signal?.throwIfAborted();
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw new NetworkError(undefined, { cause });
  }
  if (response.headers.get("X-Shortlisted-Host-Delivery") === "failed") {
    window.dispatchEvent(new Event("shortlisted-host-delivery-failed"));
  }
  if (!response.ok) throw await toProblem(response);
  if (!response.body) throw new NetworkError("The assistant stream was empty.");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let separator = /\r?\n\r?\n/.exec(buffer);
      while (separator) {
        const block = buffer.slice(0, separator.index);
        buffer = buffer.slice(separator.index + separator[0].length);
        const data = block
          .split(/\r?\n/)
          .filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).trimStart())
          .join("\n");
        if (data) onEvent(JSON.parse(data) as AGUIEvent);
        separator = /\r?\n\r?\n/.exec(buffer);
      }
      if (done) break;
    }
    if (buffer.trim()) {
      const data = buffer
        .split(/\r?\n/)
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart())
        .join("\n");
      if (data) onEvent(JSON.parse(data) as AGUIEvent);
    }
  } finally {
    reader.releaseLock();
  }
}

/**
 * The refusal carried by a body the API already sent, as the client
 * reads it.
 *
 * `toProblem` is the `fetch` half and `toProblemFromXhr` the upload
 * half, and both have to end in the same `ApiProblem`: an upload
 * reports progress precisely because `fetch` cannot, so a refusal on
 * one of them is still a refusal on the other. A body that is not the
 * RFC 7807 problem at all (a proxy's HTML error page, an empty body)
 * keeps the status it arrived with rather than being swallowed.
 */
function toProblemFromXhr(status: number, responseText: string): ApiProblem {
  let body: ProblemBody;
  try {
    body = JSON.parse(responseText) as ProblemBody;
  } catch {
    body = {
      type: "about:blank",
      title: "Unexpected response",
      status,
      code: `http_${status}`,
      detail: `The server returned ${status} with a non-JSON body.`,
    };
  }
  // Every non-ok response funnels through here, so this is the one place a
  // refused credential can be dropped: a token the API has rejected is not a
  // credential, and keeping it would earn the same 401 on every later call.
  if (body.code === "authentication_required") endSession();
  return new ApiProblem(body);
}

async function toProblem(response: Response): Promise<ApiProblem> {
  let text: string;
  try {
    text = await response.text();
  } catch {
    text = "";
  }
  return toProblemFromXhr(response.status, text);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: jsonHeaders(init?.headers as Record<string, string> | undefined, init),
    });
  } catch (cause) {
    // The browser's own message ("Failed to fetch") is
    // neither user-friendly nor stable across browsers,
    // so the UI always names the network problem; the
    // original error is kept as the cause for debugging.
    throw new NetworkError(undefined, { cause });
  }
  if (response.headers.get("X-Shortlisted-Host-Delivery") === "failed") {
    window.dispatchEvent(new Event("shortlisted-host-delivery-failed"));
  }
  if (!response.ok) throw await toProblem(response);
  // A 204 answers with no body at all, and answering it with `null`
  // would be a value the response never carried.
  if (response.status === 204) return undefined as T;
  // A stored document comes back as bytes. Reading one with `.json()`
  // would reject with a parse error, which the UI would report as
  // "the API answered with something odd" instead of opening the
  // file. The content type is what says which shape arrived, and
  // every JSON endpoint sets it.
  const contentType = response.headers.get("content-type") ?? "";
  if (!contentType.includes("json")) return (await response.blob()) as T;
  return (await response.json()) as T;
}

/**
 * An amount in one currency.
 *
 * `amount` is a decimal *string* on the wire, not a number: the
 * backend refuses to send a currency as a binary float because a
 * salary that has drifted is a wrong salary. It is formatted for
 * display as text rather than parsed and re-rendered.
 */
export interface MoneyPayload {
  amount: string;
  currency: string;
}

/** A possibly-open-ended range: either end may be absent. */
export interface MoneyRangePayload {
  min: MoneyPayload | null;
  max: MoneyPayload | null;
}

/** One cadence's projection of a salary. */
export interface NormalizedSalaryPayload {
  annual: MoneyRangePayload | null;
  monthly: MoneyRangePayload | null;
}

/**
 * The reporting-currency views. `egp` and `usd` are absent when no
 * rate was available — never zero, because no rate is not a rate of
 * zero.
 */
export interface ConvertedSalaryPayload {
  egp: NormalizedSalaryPayload | null;
  usd: NormalizedSalaryPayload | null;
}

/** The figures exactly as the posting stated them. */
export interface OriginalSalaryPayload {
  min: MoneyPayload | null;
  max: MoneyPayload | null;
  currency: string | null;
  period: string;
  raw_text: string | null;
}

/**
 * The complete salary picture of one posting.
 *
 * `null` — the whole object — is a posting that disclosed nothing at
 * all. A present `SalaryPayload` whose `original` has neither end is
 * also a disclosure of nothing, and `state` says which lifecycle the
 * figure is in: `SALARY_UNKNOWN`, `SALARY_KNOWN` or `SALARY_STALE`.
 */
export interface JobSalary {
  original: OriginalSalaryPayload;
  normalized: NormalizedSalaryPayload;
  converted: ConvertedSalaryPayload;
  bonus: MoneyPayload | null;
  equity_raw: string | null;
  state: string;
}

/** One line of the stored fit analysis, tagged by what it is. */
export interface FitExplanation {
  kind: "strength" | "gap" | "reason";
  text: string;
}

/**
 * One dimension of the stored five-dimension rubric. `evidence` is what
 * the judgment traces to — career-fact ids or verbatim posting quotes —
 * and `gaps` are the checks that could move the score; both arrive as
 * the analysis reported them and neither is derived at read time.
 */
export interface FitDimension {
  dimension: string;
  score: number;
  evidence_tier: string;
  evidence: string[];
  gaps: string[];
}

export interface JobSummary {
  id: string;
  title: string;
  company: string;
  source: string;
  url: string;
  status: string;
  remote_type: string | null;
  employment_type: string | null;
  seniority: string | null;
  location: string[];
  tags: string[];
  posted_at: string | null;
  discovered_at: string;
  deadline: string | null;
  apply_url: string | null;
  easy_apply: boolean | null;
  salary: JobSalary | null;
  /** Null when nothing has scored this posting yet, not zero. */
  fit_score: number | null;
  fit_weighted_score: number | null;
  strengths: string[];
  gaps: string[];

  fit_dimension_scores: FitDimension[];
  /**
   * The candidate's own "not interested" decision, or null when they never
   * made one. Optional because the server predates it on some fixtures and
   * because an absent field means the same as an empty one: no decision.
   * A decision about the candidate, never a posting state: the `status`
   * above is the employer's, and dismissing a posting leaves it exactly
   * where the pipeline put it.
   */
  not_interested?: NotInterestedPayload | null;
  remote_eligibility?: RemoteEligibilityEvidence | null;
  salary_comparison?: {
    classification: "PASSES_CONFIRMED" | "POSSIBLY_MATCHES" | "BELOW_MINIMUM" | "UNKNOWN";
    reason: string;
    currency: string;
    period: string;
    floor: string;
    assumptions_version: string;
    fx_rate: { source: string; rate_timestamp: string; rate: string } | null;
  } | null;
}

export interface JobDetail extends JobSummary {
  listing_evidence?: ListingEvidence | null;
  search_review?: SearchReview | null;
  description_text: string;
  requirements: string[];
  preferred_requirements: string[];
  skills: string[];
  fit_model_version: string | null;
  fit_prompt_version: string | null;
  explanations: FitExplanation[];
}

export interface SearchReview {
  content_hash: string;
  checked_at: string;
  checks: {
    listing: string;
    geographic_hiring: string;
    eligibility_country: string | null;
    personal_work_authorization: string;
    salary: string;
    application_availability: string;
    fit: string;
    automatic_submission_authorized: false;
  };
  excluded_reasons: string[];
  ranking: { basis: string; reasons: string[] };
}

export interface RemoteEligibilityEvidence {
  status: "ELIGIBLE" | "INELIGIBLE" | "UNKNOWN" | "CONFLICT";
  candidate_country_iso2: string | null;
  allowed_countries: string[];
  excluded_countries: string[];
  location_scope: string;
  work_authorization_text: string;
  supporting_excerpts: string[];
  posting_url: string;
  observed_at: string;
  source_name: string;
  posting_hash: string;
  group_version: string;
  verified: boolean;
}

export interface ListingEvidence {
  remote_eligibility?: RemoteEligibilityEvidence | null;
  content_changed?: boolean;
  status: "refreshed" | "unknown" | "closed" | "identity_changed";
  url: string;
  checked_at: string;
  excerpt: string;
  geographic_eligibility: {
    state: "confirmed" | "excluded" | "unknown";
    country: string | null;
    reason: string;
    excerpt: string;
    work_authorization: "unknown";
  };
  salary: { kind: "advertised" | "unknown"; gross_net_basis: "unknown" };
}

export interface JobListResponse {
  items: JobSummary[];
  next_cursor: string | null;
  has_more: boolean;
}

export interface ShortlistResponse {
  job_id: string;
  status: string;
  shortlisted: boolean;
}

/**
 * The candidate's own "not interested" decision about one posting.
 *
 * Deliberately not a status: the employer's posting is unchanged by it,
 * and an undo removes the decision outright rather than flagging it, so a
 * restored posting reads exactly as it did before.
 */
export interface NotInterestedPayload {
  /** The candidate's own words, or null when they gave none. */
  reason: string | null;
  /** When the decision was recorded, as the server holds it. */
  decided_at: string | null;
}

/** What a write to the decision left behind, or removed. */
export interface NotInterestedResponse {
  job_id: string;
  not_interested: boolean;
  reason: string | null;
  decided_at: string | null;
}

export interface RecommendedJob {
  job_id: string;
  title: string;
  company: string;
  company_normalized: string;
  location: string;
  remote_type: string | null;
  source: string;
  url: string;
  score: number;
  weighted_score: number;
  strengths: string[];
  gaps: string[];
  /**
   * What judged this posting. `host_agent` is the calling agent's own
   * judgement, made with no model and no API key; anything else is the
   * stored fit score. The card labels the list by this and never calls a
   * host verdict a model score.
   */
  evaluated_by?: string | null;
}

/** The candidate's newest explicit fit-scan request. */
export interface FitScanState {
  scan_id: string;
  status: "REQUESTED" | "ANSWERED" | "CANCELLED";
  jobs_requested: number;
  jobs_reviewed: number;
  requested_at: string | null;
  answered_at: string | null;
}

export interface DashboardSummary {
  new_matches: number;
  shortlisted: number;
  ready_to_apply: number;
  applied: number;
  needs_your_input: number;
  /** The statuses behind each card, so a number can be read without the code. */
  card_statuses: Record<string, string[]>;
  recommendations: RecommendedJob[];
  /** Who judged the recommended postings, or null when there are none. */
  recommended_by?: string | null;
  /** The newest scan request, or null when the candidate never asked. */
  fit_scan?: FitScanState | null;
}

export interface FunnelStage {
  stage: string;
  entity: string;
  statuses: string[];
  /** Null when the stage is not measurable in this schema, not zero. */
  count: number | null;
  supported: boolean;
  note?: string | null;
}

export interface FunnelGroupCount {
  key: string;
  count: number;
}

/**
 * One grouping question and the column that answered it.
 *
 * `dimension` and `column` are separate because four different
 * questions are asked here (`source`, `company`, `role`,
 * `location`) and each is read from a different column; a reader who
 * only had the dimension would have to guess how it was measured.
 */
export interface FunnelDimensionGroups {
  dimension: string;
  column: string;
  groups: FunnelGroupCount[];
  /** True when more distinct keys exist than `top` returned. */
  truncated: boolean;
}

export interface FunnelAnalytics {
  stages: FunnelStage[];
  applications_by: FunnelDimensionGroups[];
  top: number;
}

export interface MeasuredCount {
  key: string;
  count: number | null;
  supported: boolean;
  statuses: string[];
  note?: string | null;
}

export interface MeasuredAverage {
  column: string;
  value: number | null;
  sample_size: number;
  supported: boolean;
  note?: string | null;
}

export interface MeasuredRate {
  name: string;
  value: number | null;
  numerator: number | null;
  denominator: number;
  supported: boolean;
  note?: string | null;
}

export interface OutcomeCounts {
  applications: MeasuredCount;
  responses: MeasuredCount;
  interviews: MeasuredCount;
  rejections: MeasuredCount;
  offers: MeasuredCount;
}

export interface CurrencyAverage {
  currency: string;
  postings: number;
  average_min_annual?: string | null;
  average_max_annual?: string | null;
}

export interface SalaryAverages {
  by_currency: CurrencyAverage[];
  sample_size: number;
  note?: string | null;
}

export interface WeeklyOutcome {
  week: string;
  week_start: string;
  applications: number;
  rejections: number;
  response_rate: number | null;
  interview_rate: number | null;
  rejection_rate: number | null;
  unmeasured_rates: string[];
}

export interface ResponseAnalytics {
  outcomes: OutcomeCounts;
  rates: MeasuredRate[];
  average_fit_score: MeasuredAverage;
  average_salary: SalaryAverages;
  timeline: WeeklyOutcome[];
}

export interface SearchRunResponse {
  run_id: string;
  run_key: string;
  status: string;
  /** True when this call joined or replayed an existing run. */
  replayed: boolean;
}

/**
 * One free-text query, and what the model read out of it.
 *
 * The overrides are this search's own filters and follow
 * `POST /search`'s contract: a field the query does not name is absent,
 * so the saved preference stands. `understood` is false when the model
 * named nothing usable - the box says so rather than running a search
 * that filters nothing out and looks broken.
 */
export interface SearchOverrides {
  remote_scope?: string;
  included_roles?: string[];
  locations?: string[];
  workplace_types?: string[];
  eligibility_country?: string | null;
  eligibility_policy?: string;
  include_worldwide_remote?: boolean;
  seniority_levels?: string[];
  technologies?: string[];
  employment_types?: string[];
  industries?: string[];
}

export interface SearchParseRequest {
  query: string;
}

export interface SearchParseResponse {
  query: string;
  understood: boolean;
  overrides: SearchOverrides;
  summary: string;
}

/** One source's observed part in a run, from the run's own record. */
export interface DiscoverySourceSummary {
  name: string;
  status: string;
  fetched_count: number;
}

/** What a run searched with, in the words the candidate set. */
export interface DiscoverySearchPlan {
  roles?: string[];
  excluded_roles?: string[];
  technologies?: string[];
  locations?: string[];
  workplace_types?: string[];
  seniority_levels?: string[];
  remote_scope?: string;
  max_age_days?: number;
  shortlist?: number;
}

export interface DiscoveryRunSummary {
  run_id: string;
  run_key: string;
  status: string;
  in_progress: boolean;
  jobs_discovered: number | null;
  jobs_deduplicated: number | null;
  jobs_filtered_out: number | null;
  jobs_scored: number | null;
  /** The cap the cycle applied to the shortlist it scored. */
  jobs_shortlisted?: number | null;
  /** What the sources handed back, and how many were unique and live. */
  jobs_fetched_raw?: number | null;
  jobs_unique_live?: number | null;
  /** Postings kept because their cross-currency floor could not be checked. */
  salary_unverified?: number | null;
  window_start?: string | null;
  window_end?: string | null;
  /** `{}` when the run predates the record, which reads as "not recorded". */
  search_plan?: DiscoverySearchPlan;
  sources?: DiscoverySourceSummary[];
  created_at: string | null;
  updated_at: string | null;
  error: string | null;
}

export interface DiscoveryRunListResponse {
  items: DiscoveryRunSummary[];
}

/* -------------------------------------------------------------------------- */
/* Search settings (spec §56)                                                   */
/* -------------------------------------------------------------------------- */

/**
 * `GET /api/settings` / `PATCH /api/settings`.
 *
 * Declared here rather than in the settings feature because the
 * onboarding wizard writes the same document through
 * `features/onboarding/api.ts`, and two declarations of one payload
 * would be two contracts that can drift apart.
 *
 * `version` is the version the client read the preferences at: a
 * write carrying a stale version is refused with a 409, which is the
 * optimistic-concurrency contract, not a validation error.
 */
export interface CompanyFilterPayload {
  names: string[];
  mode: string;
}

export interface SearchLimitsPayload {
  discover: number;
  shortlist: number;
  prepare: number;
  submit: number;
  /** How far a cycle may widen a zero-auth source's fetch above `discover` (1.0 = no widening). */
  overfetch_factor: number;
}

export interface SearchSettings {
  included_roles: string[];
  excluded_roles: string[];
  role_aliases: Record<string, string>;
  locations: string[];
  remote_scope: string;
  workplace_types?: string[];
  eligibility_country?: string | null;
  eligibility_policy?: string;
  include_worldwide_remote?: boolean;
  employment_types: string[];
  seniority_levels: string[];
  min_experience_years: number;
  /** Keys are `CURRENCY/PERIOD`, e.g. `EGP/MONTH`. */
  salary_floors: Record<string, number>;
  require_disclosed_salary: boolean;
  excluded_companies: CompanyFilterPayload;
  preferred_companies: CompanyFilterPayload;
  max_age_days: number;
  complexity_ceiling: string;
  technologies: string[];
  languages: string[];
  industries: string[];
  limits: SearchLimitsPayload;
}

export interface SettingsResponse extends SearchSettings {
  version: number;
}

/** A full replacement, carrying the version it was read at. */
export type SettingsPayload = SearchSettings & { version: number };

/**
 * Which principal scheme the deployment runs.
 *
 * `local_single_user` is the default and unchanged: one candidate, and the
 * optional shared token. `accounts` gives every user their own row and
 * their own opaque session token.
 */
export type SessionMode = "local_single_user" | "accounts";

/**
 * `GET /api/auth/session`, and the body of every auth call.
 *
 * `required` says whether any request must authenticate at all; it is the
 * difference between a deployment that needs a sign-in screen and one that
 * does not. `candidate_id` and `display_name` are the principal's, or null
 * when nobody is signed in - never a placeholder identity, because a form
 * pre-filled with a stranger's name would be a lie the candidate then has
 * to find.
 *
 * `token` is returned once, by login and register only. It is never read
 * back from the API, so an ordinary session read simply omits it.
 */
export interface SessionResponse {
  mode: SessionMode;
  required: boolean;
  authenticated: boolean;
  candidate_id: string | null;
  display_name: string | null;
  token?: string;
}

export interface ActionableWorkItem {
  id: string;
  kind:
    | "NEEDS_ANSWER"
    | "REQUIRES_BROWSER_TAKEOVER"
    | "REVIEW_READY"
    | "SUBMISSION_UNCERTAIN"
    | "RUN_FAILED";
  run_id: string | null;
  job_id: string;
  application_id: string;
  status: "open";
  required_actor: "CANDIDATE";
  action_url: string;
  created_at: string;
  reason_code: string;
  company: string | null;
  job_title: string | null;
}
export interface WorkItemsPage {
  items: ActionableWorkItem[];
  open_count: number;
  has_more: boolean;
  next_cursor: string | null;
}

export interface StandingFact {
  readonly key: string;
  readonly fact_id: string | null;
  readonly label: string;
  readonly value: string;
  /** "cv" = read from the CV, "user" = said or edited by the candidate, "" = empty. */
  readonly source: "cv" | "user" | "";
  readonly hint?: string;
}

export interface StandingFacts {
  readonly slots: readonly StandingFact[];
  readonly other: readonly StandingFact[];
}

export type DecisionKind = "approve" | "skip" | "exclude_company";

export interface UserDecision {
  kind: DecisionKind;
  subject: string;
  reason: string | null;
  decided_at: string | null;
}

export interface ActivityOperation {
  operation_id: string;
  tool: string;
  state: string;
  terminal: boolean;
  created_at: string;
  updated_at: string;
  progress: Record<string, string | number>;
  error_code: string | null;
}

export const api = {
  activity: async () => {
    const body = await request<{ operations: ActivityOperation[] }>("/activity");
    if (!Array.isArray(body.operations)) {
      throw new Error("Activity returned an invalid response");
    }
    return body.operations;
  },
  decisions: async () => {
    const body = await request<{ decisions: UserDecision[] }>("/decisions");
    if (!Array.isArray(body.decisions)) {
      throw new Error("Decisions returned an invalid response");
    }
    return body.decisions;
  },
  recordDecision: (kind: DecisionKind, subject: string, reason?: string) =>
    request<UserDecision>("/decisions", {
      method: "PUT",
      body: JSON.stringify({ kind, subject, reason: reason || null }),
    }),
  removeDecision: (kind: DecisionKind, subject: string) =>
    request<{ removed: boolean }>(`/decisions${query({ kind, subject })}`, {
      method: "DELETE",
    }),
  standingFacts: () => request<StandingFacts>("/standing-facts"),
  putStandingFact: (key: string, value: string) =>
    request<StandingFact>(`/standing-facts/${encodeURIComponent(key)}`, {
      method: "PUT",
      body: JSON.stringify({ value }),
    }),
  deleteStandingFact: (key: string) =>
    request<void>(`/standing-facts/${encodeURIComponent(key)}`, { method: "DELETE" }),
  workItems: async (params: Record<string, string> = {}) => {
    const page = await request<WorkItemsPage>(`/work-items${query(params)}`);
    if (
      !Array.isArray(page.items) ||
      !Number.isInteger(page.open_count) ||
      page.open_count < 0
    ) {
      throw new Error("Work items returned an invalid response");
    }
    return page;
  },
  health: () => request<HealthResponse>("/health"),
  readiness: () => request<ReadinessResponse>("/health/ready"),
  auth: {
    session: () => request<SessionResponse>("/auth/session"),
    login: (email: string, password: string) =>
      request<SessionResponse>("/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      }),
    register: (email: string, password: string, displayName?: string) =>
      request<SessionResponse>("/auth/register", {
        method: "POST",
        body: JSON.stringify({
          email,
          password,
          // Sent only when there is one: an omitted name is not an empty
          // name, and the backend distinguishes the two.
          ...(displayName ? { display_name: displayName } : {}),
        }),
      }),
    logout: () => request<void>("/auth/logout", { method: "POST" }),
  },
  listJobs: (params?: Record<string, string>) =>
    request<JobListResponse>(`/jobs${query(params)}`),
  getJob: (jobId: string) => request<JobDetail>(`/jobs/${jobId}`),
  refreshJob: (jobId: string, eligibilityCountry?: string) =>
    request<{ job_id: string; status: string; listing_evidence: ListingEvidence }>(
      `/jobs/${encodeURIComponent(jobId)}/refresh`,
      {
        method: "POST",
        body: JSON.stringify({ eligibility_country: eligibilityCountry }),
      },
    ),
  shortlistJob: (jobId: string) =>
    request<ShortlistResponse>(`/jobs/${jobId}/shortlist`, { method: "POST" }),
  unshortlistJob: (jobId: string) =>
    request<ShortlistResponse>(`/jobs/${jobId}/shortlist`, { method: "DELETE" }),
  markNotInterested: (jobId: string, reason?: string) =>
    request<NotInterestedResponse>(`/jobs/${jobId}/not-interested`, {
      method: "POST",
      // Sent only when there is one: an omitted reason and an empty one
      // are the same statement to the backend, and sending the empty
      // string would make the request lie about the candidate's words.
      ...(reason ? { body: JSON.stringify({ reason }) } : {}),
    }),
  clearNotInterested: (jobId: string) =>
    request<NotInterestedResponse>(`/jobs/${jobId}/not-interested`, { method: "DELETE" }),
  parseSearchQuery: (body: SearchParseRequest) =>
    request<SearchParseResponse>("/search/parse", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  hostBridge: () =>
    request<{
      enabled: boolean;
      events: Array<{
        id: string;
        kind: string;
        path: string;
        state: string;
        summary: string | null;
        error: string | null;
      }>;
    }>("/host-bridge"),
  startSearch: (body: { idempotency_key: string; overrides?: SearchOverrides }) =>
    request<SearchRunResponse>("/search", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listDiscoveryRuns: () => request<DiscoveryRunListResponse>("/discovery/runs"),
  analyticsFunnel: () => request<FunnelAnalytics>("/analytics/funnel"),
  analyticsResponses: () => request<ResponseAnalytics>("/analytics/responses"),
  listApplications: (params?: Record<string, string>) =>
    request<ApplicationListResponse>(`/applications${query(params)}`),
  nextApplicationTool: (applicationId: string) =>
    request<NextToolResponse>(`/applications/${applicationId}/next-tool`),
  prepareApplication: (body: PrepareRequest) =>
    request<PrepareResponse>("/applications/prepare", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getApplicationConfirmation: (applicationId: string) =>
    request<SubmissionConfirmation>(`/applications/${applicationId}/confirmation`),
  getApplication: (applicationId: string) =>
    request<StartResponse>(`/applications/${applicationId}`),
  startApplication: (applicationId: string, body?: StartRequest) =>
    request<StartResponse>(`/applications/${applicationId}/start`, {
      method: "POST",
      ...(body ? { body: JSON.stringify(body) } : {}),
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
  getSubmissionPreview: (applicationId: string, resumeId: string | null) =>
    request<SubmissionPreview>(
      `/applications/${applicationId}/submission-preview${resumeId ? `?resume_id=${encodeURIComponent(resumeId)}` : ""}`,
    ),
  submitApplication: (
    applicationId: string,
    body: SubmitRequest,
    idempotencyKey: string,
  ) =>
    request<SubmitResponse>(`/applications/${applicationId}/submit`, {
      method: "POST",
      // The API refuses a submit with no key: a replay of one is a second
      // application sent to an employer, and nothing can answer it back
      // unless the key identifies the attempt. A key the client mints once
      // per review also survives a retry, so a dropped response re-reads
      // the recorded answer instead of pressing Submit twice.
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(body),
    }),
  skipApplication: (applicationId: string, body?: TransitionRequest) =>
    request<TransitionResponse>(
      `/applications/${applicationId}/skip`,
      transitionInit(body),
    ),
  failApplication: (applicationId: string, body?: TransitionRequest) =>
    request<TransitionResponse>(
      `/applications/${applicationId}/fail`,
      transitionInit(body),
    ),
  retryApplication: (applicationId: string, body?: TransitionRequest) =>
    request<TransitionResponse>(
      `/applications/${applicationId}/retry`,
      transitionInit(body),
    ),
  getScreenshot: (applicationId: string) =>
    request<ScreenshotResponse>(`/applications/${applicationId}/screenshot`),
  dashboardSummary: () => request<DashboardSummary>("/dashboard/summary"),
  /**
   * Ask the host agent to judge the next batch of postings.
   *
   * The server only records the request: nothing is scored here, and no
   * model is called. The agent that hosts this plugin picks the batch up
   * and sends its verdicts back.
   */
  requestFitScan: (jobs = 20) =>
    request<FitScanState>(`/fit-scans?jobs=${jobs}`, { method: "POST" }),
  latestFitScan: () => request<FitScanState | null>("/fit-scans/latest"),
  getSettings: () => request<SettingsResponse>("/settings"),
  patchSettings: (payload: SettingsPayload) =>
    request<SettingsResponse>("/settings", {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  updateSettings: (body: SettingsPayload) =>
    request<SettingsResponse>("/settings", { method: "PUT", body: JSON.stringify(body) }),
  getProfile: () => request<CandidateProfile>("/profile"),
  listCareerFacts: () => request<CareerFact[]>("/profile/facts"),
  updateProfile: (payload: ProfileEditPayload) =>
    request<CandidateProfile>("/profile", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  updateCareerFact: (factId: string, payload: FactEditPayload) =>
    request<CareerFact>(`/profile/facts/${factId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteCareerFact: (factId: string) =>
    request<unknown>(`/profile/facts/${factId}`, { method: "DELETE" }),
  listResumes: () => request<ResumeSummary[]>("/resumes"),
  listResumeVersions: (resumeId: string) =>
    request<ResumeHistoryItem[]>(`/resumes/${encodeURIComponent(resumeId)}/versions`),
  createCareerFact: (body: {
    category: CareerFact["category"];
    title: string;
    statement: string;
    organization?: string;
  }) =>
    request<CareerFact>("/profile/facts", { method: "POST", body: JSON.stringify(body) }),
  createResumeVersion: (resumeId: string, label: string) =>
    request<ResumeSummary>(`/resumes/${resumeId}/versions`, {
      method: "POST",
      body: JSON.stringify({ label }),
    }),
  renderResumePdf: (resumeId: string) =>
    request<Blob>(`/resumes/${resumeId}/pdf`, { method: "POST" }),
  /**
   * Replaces the stored document behind a resume, reporting upload
   * progress as a percentage.
   *
   * This is an `XMLHttpRequest` rather than a `fetch` upload: the
   * dialog that drives it shows real progress, and `fetch` exposes no
   * upload progress event. It is the same upload shape the onboarding
   * wizard uses - the token-aware headers, a `file` field, and an
   * `ApiProblem` for every refusal - so a file that is empty, of an
   * unsupported type or over the size cap says so in the backend's own
   * words, and a 2xx that did not carry the summary rejects rather than
   * leaving the promise unsettled.
   */
  replaceResume(
    resumeId: string,
    file: File,
    onProgress?: (percent: number) => void,
  ): Promise<ResumeReplacement> {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("PUT", `${API_BASE}/resumes/${resumeId}`);
      // The token-aware headers, so a replace is accepted on a
      // token-protected backend exactly like every other call this
      // client makes. The multipart content type is deliberately absent:
      // the browser has to set it itself, or the boundary is lost.
      for (const [name, value] of Object.entries(jsonHeaders())) {
        xhr.setRequestHeader(name, value);
      }
      xhr.upload.onprogress = (event: ProgressEvent) => {
        if (event.lengthComputable) {
          onProgress?.(Math.round((event.loaded / event.total) * 100));
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          // A 2xx with a non-JSON body (a proxy's HTML page, an empty
          // body) must reject, not hang: an exception thrown inside
          // this handler would otherwise never settle the promise.
          try {
            resolve(JSON.parse(xhr.responseText) as ResumeReplacement);
          } catch {
            reject(toProblemFromXhr(xhr.status, xhr.responseText));
          }
          return;
        }
        reject(toProblemFromXhr(xhr.status, xhr.responseText));
      };
      xhr.onerror = () => reject(new NetworkError());
      xhr.onabort = () => reject(new NetworkError("Upload aborted."));
      const form = new FormData();
      form.append("file", file);
      xhr.send(form);
    });
  },
  /** Deletes the resume and its stored document; 204 when it is gone. */
  deleteResume: (resumeId: string) =>
    request<void>(`/resumes/${resumeId}`, { method: "DELETE" }),
  /**
   * The stored document, as bytes.
   *
   * Not the rendered PDF: this is the file the candidate's browser
   * uploaded, which is the only thing that proves what is actually
   * stored. A 404 is a resume that is not theirs, and the bytes are
   * handed straight to an object URL - never read, logged or parsed.
   */
  getResumeFile: (resumeId: string) => request<Blob>(`/resumes/${resumeId}/file`),
  getAnswerBank: () => request<AnswerBankResponse>("/answer-bank"),
  createAnswerBankAnswer: (body: AnswerBankAnswerCreate) =>
    request<BankedAnswer>("/answer-bank", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  patchAnswerBankAnswer: (answerId: string, body: AnswerBankAnswerUpdate) =>
    request<BankedAnswer>(`/answer-bank/${answerId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteAnswerBankAnswer: (answerId: string) =>
    request<unknown>(`/answer-bank/${answerId}`, { method: "DELETE" }),
  getAnswerBankTriage: () => request<TriageListResponse>("/answer-bank/triage"),
  bankTriageEntry: (entryId: string, body: TriageBankRequest) =>
    request<TriageBankResponse>(`/answer-bank/triage/${entryId}/bank`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getAutomationPolicy: () => request<AutomationPolicy>("/automation/policy"),
  createAutomationPolicy: (body: AutomationPolicyCreate) =>
    request<AutomationPolicy>("/automation/policy", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  previewAutomationPolicy: (body: AutomationPolicyCreate) =>
    request<PolicyPreviewResponse>("/automation/policy/preview", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  pauseAutomationPolicy: () =>
    request<AutomationPolicy>("/automation/policy/pause", { method: "POST" }),
  revokeAutomationPolicy: () =>
    request<AutomationPolicy>("/automation/policy/revoke", { method: "DELETE" }),
  startBatch: (body: BatchStartRequest) =>
    request<BatchRun>("/automation/batches", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listBatches: (limit = 20) =>
    request<BatchRunListResponse>(`/automation/batches?limit=${limit}`),
  getBatch: (batchId: string) => request<BatchRun>(`/automation/batches/${batchId}`),
  getBatchItems: (batchId: string) =>
    request<BatchItemsResponse>(`/automation/batches/${batchId}/items`),
  pauseBatch: (batchId: string) =>
    request<BatchRun>(`/automation/batches/${batchId}/pause`, { method: "POST" }),
  cancelBatch: (batchId: string) =>
    request<BatchRun>(`/automation/batches/${batchId}/cancel`, { method: "POST" }),
  resumeBatch: (batchId: string) =>
    request<BatchRun>(`/automation/batches/${batchId}/resume`, { method: "POST" }),

  // Assistant Threads & Messages (Plan 43 / Issue #2)
  getAutomationCapabilities: () =>
    request<AutomationCapabilities>("/automation/capabilities"),
  getLlmBudget: () =>
    request<{
      currency: string;
      spent: string;
      reserved: string;
      daily_limit: string;
      remaining: string;
      next_reset: string;
      unknown_charges: number;
      denials: string[];
    }>("/budgets/llm"),
  getAtsCapabilities: () =>
    request<{
      scope: string;
      providers: {
        provider: string;
        fixture_cases_passed: number;
        fixture_cases_total: number;
        fixture_verified: boolean;
        live_portal_verification: string;
        limitations: string[];
      }[];
    }>("/ats/capabilities"),
  listAssistantThreads: () => request<AssistantThread[]>("/assistant/threads"),
  listSearchCampaigns: () => request<SearchCampaign[]>("/campaigns"),
  createSearchCampaign: (
    query: string,
    eligibilityCountry?: string,
    remoteOnly?: boolean,
  ) =>
    request<SearchCampaign>("/campaigns", {
      method: "POST",
      body: JSON.stringify({
        query,
        eligibility_country: eligibilityCountry,
        ...(remoteOnly ? { workplace_types: ["REMOTE"] } : {}),
      }),
    }),
  changeSearchCampaign: (campaign: SearchCampaign, status: SearchCampaign["status"]) =>
    request<SearchCampaign>(`/campaigns/${encodeURIComponent(campaign.id)}`, {
      method: "PATCH",
      body: JSON.stringify({ status, expected_revision: campaign.revision }),
    }),
  createAssistantThread: (body: {
    title?: string;
    campaign_id?: string;
    metadata?: Record<string, unknown>;
  }) =>
    request<AssistantThread>("/assistant/threads", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  getAssistantThread: (threadId: string) =>
    request<AssistantThread>(`/assistant/threads/${threadId}`),
  deleteAssistantThread: (threadId: string) =>
    request<void>(`/assistant/threads/${threadId}`, { method: "DELETE" }),
  listAssistantMessages: (threadId: string) =>
    request<AssistantMessage[]>(`/assistant/threads/${threadId}/messages`),
  postAssistantMessage: (
    threadId: string,
    body: {
      content: string;
      role?: string;
      provenance?: string;
      attachments?: Array<Record<string, unknown>>;
      metadata?: Record<string, unknown>;
    },
  ) =>
    request<AssistantMessage>(`/assistant/threads/${threadId}/messages`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  deleteAssistantHistory: () =>
    request<{ deleted_count: number; failed_ids: string[] }>(
      "/assistant/threads?confirm=true",
      { method: "DELETE" },
    ),

  // Connections Center (Plan 43 / Issue #2)
  listAgentCapabilities: () => request<AgentCapability[]>("/assistant/capabilities"),
  listConnections: () => request<ConnectionCapability[]>("/connections"),
  listSearchProviders: () =>
    request<ProviderCapability[]>("/connections/search/providers"),
  configureSearchProvider: (
    providerId: string,
    body: {
      enabled: boolean;
      expected_revision: number;
      allowed_scopes?: string[] | null;
    },
  ) =>
    request<ProviderCapability>(
      `/connections/search/providers/${encodeURIComponent(providerId)}/configure`,
      {
        method: "POST",
        body: JSON.stringify(body),
      },
    ),
  configureConnection: (
    serviceType: string,
    body: {
      enabled?: boolean;
      scopes?: string[];
      credentials?: Record<string, string>;
      metadata?: Record<string, unknown>;
    },
  ) =>
    request<ConnectionCapability>(`/connections/${serviceType}/configure`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  testBrowserFixture: () =>
    request<ConnectionTestResult>("/connections/browser/functional-test", {
      method: "POST",
    }),
  testSelectedCv: (resumeId: string, expectedFields: string[]) =>
    request<ConnectionTestResult>("/connections/cv_parser/functional-test", {
      method: "POST",
      body: JSON.stringify({ resume_id: resumeId, expected_fields: expectedFields }),
    }),
  testConnection: (serviceType: string) =>
    request<ConnectionTestResult>(`/connections/${serviceType}/test`, {
      method: "POST",
    }),
  disconnectConnection: (serviceType: string) =>
    request<ConnectionCapability>(`/connections/${serviceType}/disconnect`, {
      method: "POST",
    }),
  getCompatibilityMatrix: () =>
    request<CompatibilityMatrixEntry[]>("/connections/compatibility"),

  // Browser Control Lease (Plan 43 / Issue #2)
  getBrowserLease: (applicationId: string) =>
    request<ControlLease>(`/applications/${applicationId}/browser/lease`),
  takeoverBrowserLease: (
    applicationId: string,
    body?: { user_id?: string; reason?: string },
  ) =>
    request<ControlLease>(`/applications/${applicationId}/browser/lease/takeover`, {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
  handbackBrowserLease: (
    applicationId: string,
    body?: { verified?: boolean; notes?: string },
  ) =>
    request<ControlLease>(`/applications/${applicationId}/browser/lease/handback`, {
      method: "POST",
      body: JSON.stringify(body || {}),
    }),
};

function query(params?: Record<string, string>): string {
  if (!params) return "";
  const search = new URLSearchParams(params).toString();
  return search ? `?${search}` : "";
}

/**
 * The init for one of the three candidate-requested transitions.
 *
 * The body is optional on the wire, and this sends `{}` rather than
 * nothing. `skip` is a decision that needs no justification, so a
 * button that has no reason to ask for one must not be made to
 * invent one: `{}` and an absent body are the same request, and an
 * absent reason stays absent rather than becoming an empty string the
 * backend would have to strip back off.
 */
function transitionInit(body?: TransitionRequest): RequestInit {
  return { method: "POST", body: JSON.stringify(body ?? {}) };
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
/* Applications                                                                    */
/* -------------------------------------------------------------------------- */

/**
 * The closed origin vocabulary of the review screen (spec §26).
 * `PROFILE` and `CV_FACT` are read from the candidate's own
 * documents, `GENERATED_FROM_CV_AND_JD` is written from them,
 * `USER_PROVIDED` is typed by the candidate, `PREVIOUS_ANSWER` is
 * an exact prior answer for this employer, and `NEEDS_USER`
 * is a decision only the candidate can make.
 */
export type FieldOrigin =
  | "PROFILE"
  | "CV_FACT"
  | "GENERATED_FROM_CV_AND_JD"
  | "USER_PROVIDED"
  | "PREVIOUS_ANSWER"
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
  /**
   * The agent's text for a question the candidate's documents could
   * not answer, and never an answer itself: the backend keeps it out
   * of `answer` so every readiness rule still treats the field as
   * unanswered, and the review screen shows it as a draft to confirm,
   * correct or replace.
   */
  draft: string;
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
  job_title: string | null;
  company: string | null;
  canonical_posting_id: string | null;
  stage: string;
  submitted_at: string | null;
  last_activity_at: string;
  last_activity_kind: string;
  next_action: string;
  confirmation_ref: string | null;
}

/**
 * Creating an application and its plan.
 *
 * `idempotency_key` travels with the request so a retried click
 * cannot create two applications for one posting, and `mode`
 * defaults to `PREPARE_ONLY`: this call never submits.
 */
export interface PrepareRequest {
  job_id: string;
  resume_id?: string;
  url: string;
  mode: string;
  idempotency_key: string;
  user_answers?: Record<string, string>;
}

export interface PrepareResponse {
  application_id: string;
  status: string;
  mode: string;
  opened_browser: boolean;
  plan: PlanPayload;
}

export interface ApplicationListResponse {
  items: ApplicationSummary[];
  next_cursor: string | null;
  has_more: boolean;
}

export interface ToolCapability {
  name: string;
  description: string;
  requires_browser: boolean;
  requires_user_confirmation: boolean;
}

export interface NextToolResponse {
  application_id: string;
  status: string;
  mode: string;
  next_tool: ToolCapability;
  reason: string;
  available_tools: ToolCapability[];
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

/** What one start of a run is being asked to do. */
export interface StartRequest {
  /**
   * Fill the form, screenshot the review page, and stop there: the run ends
   * in `DRY_RUN_COMPLETED`, a status no endpoint submits from. Off by
   * default, so a caller that sends nothing gets the run it always got.
   */
  dry_run?: boolean;
}

/** The run's state: the plan, the checkpoint, and any pause. */
export interface StartResponse {
  application_id: string;
  status: string;
  mode: string;
  /** Whether this application stands where a dry run leaves it. */
  dry_run: boolean;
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

/** The candidate's explicit authorization to submit an application. */
export interface ApproveRequest {
  approved: boolean;
  eeo_legal: string;
  notes: string;
  source?: "review";
  preview_token?: string;
  resume_id?: string | null;
}

export interface ApproveResponse {
  application_id: string;
  approved: boolean;
  eeo_legal: string;
  authorization_id?: string;
}

export interface SubmissionPreview {
  preview_token: string;
  snapshot: {
    application_id: string;
    employer: string;
    recipient: string;
    posting_url: string;
    resume_id: string | null;
    resume_hash: string | null;
    resume_label: string | null;
    attachments: string[];
    fields: {
      field_id: string;
      label: string;
      answer: string;
      category: string;
      origin: string;
      required: boolean;
      resume_id: string | null;
    }[];
    observed_fields: {
      id: string;
      label: string;
      value: string | null;
      required: boolean;
    }[];
  };
}

/** The submit call: the decision travels with it. */
export interface SubmitRequest {
  approval: ApproveRequest | null;
  resume_id: string | null;
  authorization_id?: string;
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

/** The three status changes a candidate asks for by hand. */
export type TransitionEvent = "skip" | "fail" | "retry";

/**
 * The candidate's reason for asking for one of them.
 *
 * Never required and never longer than the API accepts. A reason
 * travels on the `application.status_changed` event rather than into
 * a column, and `skip` is a decision that needs no justification,
 * which is why the whole body may be omitted.
 */
export interface TransitionRequest {
  reason?: string;
}

/**
 * The status after the request, and whether this call changed it.
 *
 * `changed: false` is the idempotent answer, not an error: the
 * application was already in the status this request asks for, so
 * nothing was written and no event was published. A double-clicked
 * "Mark as failed" is a client asking the same question twice, and
 * the honest answer to it is this one.
 *
 * `status` is the server's own answer and is the only status this
 * client may show: a transition the UI predicted rather than asked
 * about would be a transition that never happened.
 */
export interface TransitionResponse {
  application_id: string;
  /** The status AFTER the transition. */
  status: string;
  /** The status BEFORE it. */
  previous_status: string;
  event: TransitionEvent;
  attempt: number;
  changed: boolean;
  /** The reason as recorded, or an empty string when none was given. */
  reason: string;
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

/**
 * The candidate's own corrections to the extracted profile.
 *
 * `full_name` and `email` are required because the domain object has
 * no form without them, so a payload that dropped either would be
 * asking for a profile with no identity. Every other field is
 * nullable because this is a full replacement PUT: what arrives
 * replaces what is stored, so an empty field means "the candidate
 * does not have one of these" rather than "leave it alone", and the
 * caller has to send the whole profile back.
 */
export interface ProfileEditPayload {
  full_name: string;
  email: string;
  phone: string | null;
  location_city: string | null;
  location_country: string | null;
  headline: string | null;
  summary: string | null;
  links: string[];
}

/**
 * The candidate's corrections to one career fact.
 *
 * Every member is optional because `PATCH` is a partial update: an
 * omitted field is left alone, an empty string clears a text field,
 * and an explicit null clears a date or duration. `category`,
 * `evidence`, `origin` and `confidence` are absent on purpose, so a
 * write through here cannot move a fact between categories or
 * re-point the evidence it is grounded in.
 */
export interface FactEditPayload {
  title?: string | null;
  organization?: string | null;
  description?: string | null;
  started_on?: string | null;
  ended_on?: string | null;
  months_duration?: number | null;
  allowed_for_application?: boolean;
  is_current?: boolean;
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

/**
 * A replacement, as the API answers it.
 *
 * The summary the selection screen reads, plus what the caller should
 * say: the parser's notes and whether the bytes were already stored.
 * The upload answers with both, and a replacement that hid them would
 * leave the candidate unwarned about a file with no text layer, or
 * silent about a file that was already there.
 */
export interface ResumeReplacement {
  id: string;
  label: string;
  kind: string;
  filename: string;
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
  /**
   * When the candidate approved this answer, and null while it waits
   * (spec §32). Optional because the answer-bank page does not render
   * it: an approval is recorded once and re-approving keeps the
   * original moment, so the API sends it for a client that needs to
   * show the history rather than for this screen.
   */
  approved_at?: string | null;
  needs_adaptation: boolean;
  source_application_id: string | null;
  company: string | null;
  variants: string[];
}

export interface AnswerBankResponse {
  answers: BankedAnswer[];
}

/**
 * One question a run asked that nothing in the bank could answer
 * (plan 27).
 *
 * The question is carried verbatim because that is what the
 * candidate recognises from the form, and it arrives with the
 * shape the extractor saw - `field_type` is the control kind and
 * `category` is the question's subject - so answering it is
 * filling in a known slot rather than describing it again.
 * `application_id` is the *first* application that asked: the
 * queue deduplicates by question, so it says where a question
 * came from rather than where it last recurred.
 */
export interface TriageEntry {
  id: string;
  question: string;
  category: string;
  field_type: string;
  application_id: string;
  created_at: string;
}

export interface TriageListResponse {
  entries: TriageEntry[];
}

/**
 * The candidate's answer for one queued question.
 *
 * The answer text is the whole point: the question is unanswered
 * precisely because nothing in the CV answers it, so the words are
 * the candidate's own and the server refuses anything else. The
 * bank's gates then run unchanged - approval, category, the
 * demographic scan - so a refusal names its rule.
 */
export interface TriageBankRequest {
  answer: string;
  variants?: string[];
}

/** The banked answer the write produced, and the queue entry it closed. */
export interface TriageBankResponse {
  answer: BankedAnswer;
  entry: TriageEntry;
}

/**
 * The fields one banked answer may be updated with.
 *
 * Every member is optional because `PATCH` is a partial update: an
 * approval is its own act (spec §32 — nothing becomes reusable without
 * the candidate saying so), so an edit to the text does not silently
 * approve the answer it is written into.
 */
export interface AnswerBankAnswerUpdate {
  answer?: string;
  approved?: boolean;
  needs_adaptation?: boolean;
}

/**
 * A new banked answer, written in one request.
 *
 * `approved` is required on the wire: the bank refuses an answer
 * without an explicit approval (spec §32), so there is no default to
 * pre-fill here and nothing to hide.
 */
export interface AnswerBankAnswerCreate {
  question: string;
  answer: string;
  category: string;
  variants?: string[];
  approved: boolean;
}

// ---------------------------------------------------------------------------
// Automation & Batch Applications (Plan 42)
// ---------------------------------------------------------------------------

export type AutoApplyMode =
  | "DISCOVER_ONLY"
  | "PREPARE_ONLY"
  | "REVIEW_EACH"
  | "BATCH_CONFIRMED"
  | "AUTO_APPLY_ELIGIBLE";

export interface AutomationCapabilities {
  supports_unattended_submission: boolean;
  policy_revision: number;
  modes: {
    mode: AutoApplyMode;
    available: boolean;
    batch_available: boolean;
    reason: string | null;
    required_setup: string[];
  }[];
}

export type SalaryUnknownPolicy = "ACCEPT" | "REJECT" | "PREFER_STATED";

export interface AutomationPolicy {
  id: string;
  candidate_id: string;
  mode: AutoApplyMode;
  roles: string[];
  locations: string[];
  seniority_levels: string[];
  remote_types: string[];
  source_allowlist: string[];
  excluded_domains: string[];
  excluded_companies: string[];
  min_fit_score: number;
  salary_unknown_policy: SalaryUnknownPolicy;
  max_apps_per_run: number;
  max_apps_per_day: number;
  max_apps_per_week: number;
  max_apps_per_employer: number;
  schedule: string | null;
  is_recurring_submit: boolean;
  policy_version: number;
  confirmed_at: string;
  revoked_at: string | null;
  is_active: boolean;
  allows_auto_submit: boolean;
  created_at: string;
}

export interface AutomationPolicyCreate {
  mode: AutoApplyMode;
  roles?: string[];
  locations?: string[];
  seniority_levels?: string[];
  remote_types?: string[];
  source_allowlist?: string[];
  excluded_domains?: string[];
  excluded_companies?: string[];
  min_fit_score?: number;
  salary_unknown_policy?: SalaryUnknownPolicy;
  max_apps_per_run?: number;
  max_apps_per_day?: number;
  max_apps_per_week?: number;
  max_apps_per_employer?: number;
  schedule?: string | null;
  is_recurring_submit?: boolean;
}

export interface PolicyPreviewResponse {
  mode: string;
  filters_summary: string;
  sample_matching_roles: string[];
  estimated_daily_budget: number;
  requires_recurring_consent: boolean;
}

export interface BatchRun {
  id: string;
  candidate_id: string;
  mode: AutoApplyMode;
  status:
    | "QUEUED"
    | "RUNNING"
    | "PAUSED"
    | "COMPLETED"
    | "PARTIALLY_COMPLETED"
    | "CANCELLED"
    | "NEEDS_ATTENTION"
    | "FAILED";
  total: number;
  succeeded: number;
  failed: number;
  skipped: number;
  uncertain: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface BatchRunListResponse {
  items: BatchRun[];
}

export interface BatchStartRequest {
  job_ids: string[];
  idempotency_key: string;
  mode: AutoApplyMode;
  policy_id?: string;
}

export interface BatchRunItem {
  id: string;
  batch_run_id: string;
  candidate_id: string;
  job_id: string;
  application_id: string | null;
  status: string;
  attempt: number;
  policy_version: number;
  error_detail: string | null;
  created_at: string;
}

export interface BatchItemsResponse {
  items: BatchRunItem[];
}

export interface AgentCapability {
  name: string;
  description: string;
  state: string;
  handoff?: string | null;
}

export interface ToolCallReceipt {
  status?: "COMPLETED" | "FAILED" | "BLOCKED";
  call_id: string;
  tool_name: string;
  input_args: Record<string, unknown>;
  output_result?: unknown;
  error?: string | null;
  executed_at?: string | null;
}

export interface AssistantMessage {
  id: string;
  thread_id: string;
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  provenance: "USER_AUTHORITATIVE" | "TOOL_EVIDENCE" | "DOCUMENT_EVIDENCE" | "INFERRED";
  attachments: Array<Record<string, unknown>>;
  tool_calls: ToolCallReceipt[];
  created_at: string;
  metadata: Record<string, unknown>;
}

export interface SearchCampaign {
  eligibility_country?: string | null;
  id: string;
  name: string;
  query: string;
  preferences: SearchSettings;
  preferences_version: string;
  source_names: string[];
  revision: number;
  status: "ACTIVE" | "PAUSED" | "CANCELLED";
  last_run_key: string | null;
  policy_version: number | null;
  submission_authorized: false;
}

export interface AssistantThread {
  id: string;
  candidate_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  campaign_id?: string | null;
  active_application_id?: string | null;
  metadata: Record<string, unknown>;
}

export interface ProviderCapability {
  service_type: string;
  provider_id: string;
  supported: boolean;
  configured: boolean;
  enabled: boolean;
  authorized: boolean;
  reason: string | null;
  declared_scopes: string[];
  allowed_scopes: string[];
  revision: number;
  test_only: boolean;
  configuration_mode: string;
  healthy: boolean | null;
  operational: boolean;
}

export interface ConnectionCapability {
  configuration_mode?: string;
  test_only?: boolean;
  supported?: boolean;
  configured?: boolean;
  healthy?: boolean | null;
  authorized?: boolean;
  operational?: boolean;
  reason?: string | null;
  providers?: string[];
  service_type:
    | "search"
    | "browser"
    | "email"
    | "cv_parser"
    | "models"
    | "voice"
    | "brave_search"
    | "webmcp"
    | "github"
    | "playwright_mcp";
  name: string;
  status:
    | "connected"
    | "available"
    | "not_configured"
    | "unconfigured"
    | "connecting"
    | "expired"
    | "degraded"
    | "blocked"
    | "disconnected";
  enabled: boolean;
  scopes: string[];
  metadata: Record<string, unknown>;
  last_tested_at?: string | null;
  error_message?: string | null;
}

export interface CompatibilityMatrixEntry {
  ats_name: string;
  direct_fill: boolean;
  questionnaire_fill: boolean;
  file_upload: boolean;
  status_tracking: boolean;
  notes: string;
}

export interface ConnectionTestResult {
  test_only?: boolean;
  inspected_fields?: number | null;
  filled_fields?: number | null;
  submission_attempts?: number | null;
  external_requests?: number | null;
  probe_type?: string | null;
  provenance?: string | null;
  scope?: string | null;
  provider?: string | null;
  observed_at?: string | null;
  service_type: string;
  status: string;
  success: boolean;
  latency_ms: number;
  message: string;
}

export interface ControlLease {
  session_id: string;
  application_id: string;
  state: "AGENT_EXCLUSIVE" | "USER_TAKEOVER" | "INTERVENTION_REQUIRED" | "RELEASED";
  intervention_type:
    | "NONE"
    | "MFA"
    | "CAPTCHA"
    | "LOGIN"
    | "CUSTOM_FIELD"
    | "UNSUPPORTED_UPLOAD"
    | "PAYMENT_GATEWAY";
  intervention_reason?: string | null;
  taken_over_by?: string | null;
  acquired_at: string;
  last_checkpoint_url?: string | null;
  last_checkpoint_at?: string | null;
  checkpoint_verification_status: string;
  metadata: Record<string, unknown>;
}

export interface ResumeHistoryItem {
  id: string;
  resume_id: string;
  entry_type: "document" | "tailoring_version";
  kind: string;
  label: string;
  parent_resume_id: string | null;
  parent_version_id: string | null;
  created_at: string | null;
  selectable: boolean;
  artifact_available: boolean;
  version_number: number | null;
}
