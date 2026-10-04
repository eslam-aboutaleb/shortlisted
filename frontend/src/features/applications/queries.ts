/**
 * Query hooks for the application feature.
 *
 * `lib/queries.ts` holds the app-wide policy and the hooks
 * every page shares. The application review screen reads five
 * resources together and needs them to settle as one screen,
 * so its hooks live beside the screen that owns them rather
 * than widening the shared module.
 *
 * No hook here pins a retry count: the policy belongs to the
 * `QueryClient`, so a test can set `retry: false` and have it
 * honoured, and the app keeps its one retry.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  api,
  type AnswersResponse,
  type CareerFact,
  type JobDetail,
  type ResumeSummary,
  type StartResponse,
} from "@/lib/api";

const RESOURCE_STALE_MS = 30_000;

export const applicationKeys = {
  detail: (id: string) => ["application", id] as const,
  answers: (id: string) => ["application-answers", id] as const,
  job: (id: string) => ["job", id] as const,
  resumes: ["resumes"] as const,
  facts: ["career-facts"] as const,
};

export function useApplicationDetail(id: string) {
  return useQuery({
    queryKey: applicationKeys.detail(id),
    queryFn: () => api.getApplication(id),
    enabled: id.length > 0,
    staleTime: RESOURCE_STALE_MS,
  });
}

export function useAnswers(id: string) {
  return useQuery({
    queryKey: applicationKeys.answers(id),
    queryFn: () => api.listAnswers(id),
    enabled: id.length > 0,
    staleTime: RESOURCE_STALE_MS,
  });
}

/**
 * The job the application targets. A review screen that cannot
 * name the company is a review screen the candidate cannot
 * check, so this failure is surfaced rather than hidden behind
 * a placeholder.
 */
export function useJob(jobId: string | null) {
  return useQuery({
    queryKey: applicationKeys.job(jobId ?? ""),
    queryFn: () => api.getJob(jobId as string),
    enabled: jobId !== null && jobId.length > 0,
    staleTime: RESOURCE_STALE_MS,
  });
}

export function useResumeList() {
  return useQuery({
    queryKey: applicationKeys.resumes,
    queryFn: () => api.listResumes(),
    staleTime: RESOURCE_STALE_MS,
  });
}

/** Career facts, so a generated answer can name the text it came from. */
export function useCareerFacts() {
  return useQuery({
    queryKey: applicationKeys.facts,
    queryFn: () => api.listCareerFacts(),
    staleTime: RESOURCE_STALE_MS,
  });
}

/** Write one answer. The response is the stored answer, not the sent text. */
export function usePatchAnswer(applicationId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { answerId: string; value: string }) =>
      api.patchAnswer(applicationId, input.answerId, input.value),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: applicationKeys.answers(applicationId),
      });
      void client.invalidateQueries({
        queryKey: applicationKeys.detail(applicationId),
      });
    },
  });
}

/** Save the candidate's own answers as a draft. Never submits. */
export function usePutAnswers(applicationId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (answers: Record<string, string>) =>
      api.putAnswers(applicationId, answers),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: applicationKeys.answers(applicationId),
      });
      void client.invalidateQueries({
        queryKey: applicationKeys.detail(applicationId),
      });
    },
  });
}

/**
 * Record the decision, then submit.
 *
 * The two calls are one act, so they are one function: a submit
 * that does not carry its own approval is refused by the
 * backend (spec §53), and a caller that could reach `/submit`
 * without passing through `/approve` would be a caller that can
 * submit without the round trip the review screen promises.
 */
export function useSubmitApplication(applicationId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      approval: { approved: boolean; eeo_legal: string; notes: string };
      resumeId: string | null;
    }) => {
      await api.approveApplication(applicationId, input.approval);
      return api.submitApplication(applicationId, {
        approval: input.approval,
        resume_id: input.resumeId,
      });
    },
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: applicationKeys.detail(applicationId),
      });
      void client.invalidateQueries({ queryKey: ["applications"] });
    },
  });
}

export function usePauseApplication(applicationId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api.pauseApplication(applicationId),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: applicationKeys.detail(applicationId),
      });
    },
  });
}

export function useResumeApplication(applicationId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      token: string;
      answers?: Record<string, string>;
      credentialRef?: string | null;
    }) =>
      api.resumeApplication(applicationId, {
        token: input.token,
        answers: input.answers ?? {},
        credential_ref: input.credentialRef ?? null,
      }),
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: applicationKeys.detail(applicationId),
      });
    },
  });
}

export type { AnswersResponse, CareerFact, JobDetail, ResumeSummary, StartResponse };
