/**
 * Onboarding API client.
 *
 * `lib/api.ts` is the shared typed client but does not carry
 * the wizard endpoints (resumes, profile, facts). This module
 * reuses its `API_BASE`, `ApiProblem`, `NetworkError` and
 * `jsonHeaders`, so every failure the wizard surfaces is
 * still an `ApiProblem` with a stable `code` rather than a
 * parsed string, and every request carries the API token
 * when one is configured.
 *
 * Upload uses `XMLHttpRequest` rather than `fetch`: the wizard
 * shows real upload progress, and `fetch` exposes no upload
 * progress event.
 */

import {
  API_BASE,
  ApiProblem,
  NetworkError,
  jsonHeaders,
  type ProblemBody,
  type SettingsPayload,
  type SettingsResponse,
} from "@/lib/api";

import type {
  CandidateProfile,
  CareerFact,
  ResumeSummary,
  ResumeUploadResponse,
} from "./types";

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
  if (!response.ok) throw await toProblem(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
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
      detail: `The server returned ${status}.`,
    };
  }
  return new ApiProblem(body);
}

export const onboardingApi = {
  /** Uploads a CV, reporting progress as a percentage. */
  uploadResume(
    file: File,
    onProgress: (percent: number) => void,
  ): Promise<ResumeUploadResponse> {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/resumes`);
      // The token-aware headers, so an upload is accepted
      // on a token-protected backend exactly like every
      // other call this client makes.
      for (const [name, value] of Object.entries(jsonHeaders())) {
        xhr.setRequestHeader(name, value);
      }
      xhr.upload.onprogress = (event: ProgressEvent) => {
        if (event.lengthComputable) {
          onProgress(Math.round((event.loaded / event.total) * 100));
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          // A 2xx with a non-JSON body (a proxy's HTML error
          // page, an empty body) must reject, not hang: an
          // exception thrown inside this handler would
          // otherwise never settle the promise.
          try {
            resolve(JSON.parse(xhr.responseText) as ResumeUploadResponse);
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

  listResumes(): Promise<ResumeSummary[]> {
    return request<ResumeSummary[]>("/resumes");
  },

  extractProfileFromResume(
    resumeId: string,
  ): Promise<{ resume_id: string; parsing_mode?: "server" | "host" }> {
    return request<{ resume_id: string; parsing_mode?: "server" | "host" }>(
      `/resumes/${encodeURIComponent(resumeId)}/extract-profile`,
      { method: "POST" },
    );
  },

  /** The extracted profile; 404 while parsing is still in flight. */
  getProfile(): Promise<CandidateProfile> {
    return request<CandidateProfile>("/profile");
  },

  listFacts(): Promise<CareerFact[]> {
    return request<CareerFact[]>("/profile/facts");
  },

  updateProfile(profile: CandidateProfile): Promise<CandidateProfile> {
    return request<CandidateProfile>("/profile", {
      method: "PUT",
      body: JSON.stringify(profile),
    });
  },

  updateFact(factId: string, patch: Partial<CareerFact>): Promise<CareerFact> {
    return request<CareerFact>(`/profile/facts/${factId}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
  },

  getSettings(): Promise<SettingsResponse> {
    return request<SettingsResponse>("/settings");
  },

  updateSettings(payload: SettingsPayload): Promise<SettingsResponse> {
    return request<SettingsResponse>("/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },
};
