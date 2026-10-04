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
    request<unknown>(`/applications${query(params)}`),
  dashboardSummary: () => request<unknown>("/dashboard/summary"),
  updateSettings: (body: unknown) =>
    request<unknown>("/settings", { method: "PUT", body: JSON.stringify(body) }),
  getAnswer: (applicationId: string) =>
    request<unknown>(`/applications/${applicationId}/answers`),
  putAnswer: (applicationId: string, body: unknown) =>
    request<unknown>(`/applications/${applicationId}/answers`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  submit: (applicationId: string) =>
    request<unknown>(`/applications/${applicationId}/submit`, { method: "POST" }),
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
