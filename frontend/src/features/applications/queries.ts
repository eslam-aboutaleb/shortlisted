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

import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { useRef } from "react";

import {
  api,
  type AnswersResponse,
  type ApplicationListResponse,
  type CareerFact,
  type JobDetail,
  type ResumeSummary,
  type StartResponse,
  type TransitionEvent,
  type TransitionResponse,
} from "@/lib/api";

/** The three transition calls, named so the hook can pick one by event. */
type TransitionMethod = "skipApplication" | "failApplication" | "retryApplication";

const RESOURCE_STALE_MS = 30_000;

export const applicationKeys = {
  detail: (id: string) => ["application", id] as const,
  answers: (id: string) => ["application-answers", id] as const,
  job: (id: string) => ["job", id] as const,
  resumes: ["resumes"] as const,
  facts: ["career-facts"] as const,
  /** The cursor-paginated list. The `["applications"]` prefix is shared with the flat list hook so every invalidation reaches both. */
  pages: ["applications", "pages"] as const,
};

/**
 * The reads an application action moves besides its own.
 *
 * A skip, a failure, a retry or a submit changes which statuses the
 * candidate's applications are in, and two screens — the dashboard's
 * cards and the funnel — are nothing *but* a count of those statuses.
 * Leaving them alone means a dashboard that still says "1 ready to
 * apply" after that one was submitted, which is a number that has been
 * quietly telling the candidate something untrue since the click.
 *
 * Both keys are invalidated rather than patched: the counts are the
 * server's to compute, and a client that recomputed them would be
 * guessing at what the backend's next read will say.
 */
const DERIVED_READ_KEYS = [["dashboard-summary"], ["analytics-funnel"]] as const;

function invalidateDerivedReads(client: QueryClient): void {
  for (const key of DERIVED_READ_KEYS) {
    void client.invalidateQueries({ queryKey: key });
  }
}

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
 *
 * The submit carries a key of its own, minted once per mounted review
 * screen. The API refuses a submit that carries nothing for it to
 * recognise a replay by, and a key that is not regenerated on a retry
 * is what turns "the response was lost, press it again" into the same
 * answer instead of a second application. `/approve` needs no key: it
 * is already idempotent, and the approval it records authorises
 * nothing on its own.
 */
export function useSubmitApplication(applicationId: string) {
  const client = useQueryClient();
  const submitKey = useRef(`submit:${applicationId}:${Date.now().toString(36)}`);
  return useMutation({
    mutationFn: async (input: {
      approval: { approved: boolean; eeo_legal: string; notes: string };
      resumeId: string | null;
      previewToken: string;
    }) => {
      const authorization = await api.approveApplication(applicationId, {
        ...input.approval,
        preview_token: input.previewToken,
        resume_id: input.resumeId,
      });
      if (!authorization.authorization_id)
        throw new Error(
          "The server did not authorize this submission. Review the final preview again.",
        );
      return api.submitApplication(
        applicationId,
        {
          approval: input.approval,
          resume_id: input.resumeId,
          authorization_id: authorization.authorization_id,
        },
        submitKey.current,
      );
    },
    onSuccess: () => {
      void client.invalidateQueries({
        queryKey: applicationKeys.detail(applicationId),
      });
      void client.invalidateQueries({ queryKey: ["applications"] });
      invalidateDerivedReads(client);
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
      api[transitionMethod[event]](
        applicationId,
        input.reason ? { reason: input.reason } : {},
      ),
    onSuccess: (response) => {
      client.setQueryData(applicationKeys.detail(applicationId), (previous) =>
        previous ? { ...previous, status: response.status } : previous,
      );
      if (invalidate === "detail") {
        void client.invalidateQueries({
          queryKey: applicationKeys.detail(applicationId),
        });
      } else {
        void client.invalidateQueries({ queryKey: ["applications"] });
      }
      // Every transition moves a status between the buckets the
      // dashboard cards and the funnel count, whichever of the detail
      // and the list the run itself made stale.
      invalidateDerivedReads(client);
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
  ApplicationListResponse,
  CareerFact,
  JobDetail,
  ResumeSummary,
  StartResponse,
  TransitionResponse,
};

/* -------------------------------------------------------------------------- */
/* The paginated list (spec §75)                                               */
/* -------------------------------------------------------------------------- */

/**
 * Reduce the loaded pages to what the page renders.
 *
 * The cursor is opaque: the page never builds one, it only replays the
 * `next_cursor` it was given. A page that says `has_more` but sends no
 * `next_cursor` cannot be advanced, so `canLoadMore` is false rather
 * than a button that would refetch the first page and render the same
 * rows again — the same rule the jobs list follows.
 */
export function applicationPageState(pages: readonly ApplicationListResponse[]): {
  items: ApplicationListResponse["items"];
  hasMore: boolean;
  nextCursor: string | null;
  canLoadMore: boolean;
} {
  // `has_more` and `next_cursor` describe the page the candidate is
  // standing on, not the walk so far: once the last page loaded says
  // it is the last one, there is nothing further to ask for.
  const last = pages.at(-1);
  const nextCursor = last?.next_cursor ?? null;
  const hasMore = last?.has_more ?? false;
  return {
    items: pages.flatMap((page) => page.items),
    hasMore,
    nextCursor,
    canLoadMore: hasMore && nextCursor !== null,
  };
}

/**
 * The candidate's applications, one page per cursor the API hands back.
 *
 * The page size is the server's own default: no `limit` is sent, so the
 * number of rows is decided by the same constant the API applies to
 * every other caller rather than by a figure written here that could
 * drift from it.
 *
 * The key keeps the `["applications"]` prefix the flat hook uses, so
 * every existing invalidation — a submit, a retry, a prepared
 * application — reaches this list too.
 */
export function useApplicationPages(params: Record<string, string> = {}) {
  const query = useInfiniteQuery({
    queryKey: [...applicationKeys.pages, params],
    queryFn: ({ pageParam }) =>
      api.listApplications(
        pageParam === null ? params : { ...params, cursor: pageParam },
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor,
    placeholderData: keepPreviousData,
    staleTime: RESOURCE_STALE_MS,
  });
  return { ...query, pages: query.data?.pages ?? [] };
}
