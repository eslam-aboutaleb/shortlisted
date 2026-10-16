import { API_BASE, ApiProblem, jsonHeaders, type ProblemBody } from "@/lib/api";

export interface ResumeRequirementRating {
  id: string;
  kind: "required" | "preferred" | "job_skill";
  text: string;
  status: "supported" | "partial" | "not_found" | "unclear";
  evidence_quote: string;
  explanation: string;
  recommendation: string;
}

export interface ResumeJobRating {
  resume_id: string;
  job_id: string;
  job_title: string;
  company: string;
  score: number | null;
  required_coverage: number | null;
  preferred_coverage: number | null;
  summary: string;
  requirements: ResumeRequirementRating[];
}

export interface TailoredResumeResult {
  resume_id: string;
  label: string;
  filename: string;
  kind: string;
  parent_resume_id: string;
  job_id: string;
  version_id: string;
  tailored_text: string;
  rationale: string;
  claim_report: Record<string, unknown>;
  ats_report: Record<string, unknown>;
}

async function readResponse<T>(response: Response): Promise<T> {
  if (response.ok) return (await response.json()) as T;
  let body: ProblemBody;
  try {
    body = (await response.json()) as ProblemBody;
  } catch {
    body = {
      type: "about:blank",
      title: "Request failed",
      status: response.status,
      code: "request_failed",
      detail: response.statusText || "The request could not be completed.",
    };
  }
  throw new ApiProblem(body);
}

export const resumeCoachApi = {
  rate: async (resumeId: string, jobId: string): Promise<ResumeJobRating> => {
    const response = await fetch(
      `${API_BASE}/resumes/${encodeURIComponent(resumeId)}/jobs/${encodeURIComponent(jobId)}/rating`,
      { method: "POST", headers: jsonHeaders() },
    );
    return readResponse<ResumeJobRating>(response);
  },
  tailor: async (
    resumeId: string,
    jobId: string,
    instructions: string,
  ): Promise<TailoredResumeResult> => {
    const response = await fetch(
      `${API_BASE}/resumes/${encodeURIComponent(resumeId)}/jobs/${encodeURIComponent(jobId)}/tailoring`,
      {
        method: "POST",
        headers: jsonHeaders(undefined, { body: JSON.stringify({ instructions }) }),
        body: JSON.stringify({ instructions }),
      },
    );
    return readResponse<TailoredResumeResult>(response);
  },
  download: async (resumeId: string): Promise<Blob> => {
    const response = await fetch(
      `${API_BASE}/resumes/${encodeURIComponent(resumeId)}/file`,
      { headers: jsonHeaders({ Accept: "application/pdf" }) },
    );
    if (!response.ok) {
      await readResponse<never>(response);
    }
    return response.blob();
  },
};
