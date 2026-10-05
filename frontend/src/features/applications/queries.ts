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
  type TransitionEvent,
  type TransitionResponse,
} from "@/lib/api";

/** The three transition calls, named so the hook can pick one by event. */
type TransitionMethod =
  | "skipApplication"
  | "failApplication"
  | "retryApplication";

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

/**
 * The three status changes the candidate asks for by hand.
 *
 * All three are the same act: ask the state machine, then report the
 * answer. Two rules shape what follows the call:
 *
 *  - **The status is never predicted.** Every transition writes the
 *    server's own `status` into the cached detail. A UI that moved the
 *    badge to "Failed" before the backend agreed would be claiming a
 *    transition that may have been refused, or may have been a no-op.
 *  - **`changed: false` is a success.** It means the application was
 *    already in the status asked for, so nothing was written. It comes
 *    back through `onSuccess` like any other answer, because it is one.
 *
 * The one key each invalidates is chosen from what the transition does
 * to the run, not from habit:
 *
 *  - `skip` and `fail` end the run. The backend closes the run's
 *    browser and drops it from the registry, so the detail it serves
 *    next has no live pause, no filled steps and no screenshots: the
 *    detail is re-read rather than patched.
 *  - `retry` keeps the run - a submission being retried may still hold
 *    the browser it crashed in - so nothing the detail holds has gone
 *    stale. What moved is the application's status in the list and in
 *    the counts that read it, so the list is re-read.
 */

/** Which client call each event is. */
const transitionMethod = {
  skip: "skipApplication",
  fail: "failApplication",
  retry: "retryApplication",
} as const satisfies Record<TransitionEvent, TransitionMethod>;

function useTransition(
  applicationId: string,
  event: TransitionEvent,
  invalidate: "detail" | "list",
) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { reason?: string } = {}) =>
      api[transitionMethod[event]](applicationId, input.reason ? { reason: input.reason } : {}),
    onSuccess: (response) => {
      client.setQueryData(applicationKeys.detail(applicationId), (previous) =>
        previous ? { ...previous, status: response.status } : previous,
      );
      if (invalidate === "detail") {
        void client.invalidateQueries({
          queryKey: applicationKeys.detail(applicationId),
        });
        return;
      }
      void client.invalidateQueries({ queryKey: ["applications"] });
    },
  });
}

export function useSkipApplication(applicationId: string) {
  return useTransition(applicationId, "skip", "detail");
}

export function useFailApplication(applicationId: string) {
  return useTransition(applicationId, "fail", "detail");
}

export function useRetryApplication(applicationId: string) {
  return useTransition(applicationId, "retry", "list");
}

export type {
  AnswersResponse,
  CareerFact,
  JobDetail,
  ResumeSummary,
  StartResponse,
  TransitionResponse,
};
