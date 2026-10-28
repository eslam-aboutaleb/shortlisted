/**
 * Query hooks for the jobs feature (spec §40, §74).
 *
 * `lib/queries.ts` holds the app-wide policy and the hooks every page
 * shares. The jobs list paginates by cursor, which is a query shape
 * the shared module does not have, so the hook lives here beside the
 * page that owns it.
 *
 * No hook pins a retry count: the policy belongs to the
 * `QueryClient`, so a test can set `retry: false` and have it
 * honoured, and the app keeps its one retry.
 */

import {
  keepPreviousData,
  useMutation,
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { api, type JobListResponse, type JobSummary } from "@/lib/api";

import type { JobFilters } from "./types";
import { jobQueryParams, validSalaryFilter, validResidenceFilter } from "./types";

const RESOURCE_STALE_MS = 30_000;

export const jobKeys = {
  list: (params: Record<string, string>) => ["jobs", params] as const,
  detail: (id: string) => ["job", id] as const,
};

/** One posting, with its stored fit analysis. */
export function useJob(jobId: string | null) {
  return useQuery({
    queryKey: jobKeys.detail(jobId ?? ""),
    queryFn: () => api.getJob(jobId as string),
    enabled: jobId !== null && jobId.length > 0,
    staleTime: RESOURCE_STALE_MS,
  });
}

/** The request path one page of the list is read at. */
export function jobListRequest(
  filters: JobFilters,
  cursor: string | null,
): Record<string, string> {
  const params = jobQueryParams(filters);
  if (cursor !== null) params.cursor = cursor;
  return params;
}

/**
 * Reduce the loaded pages to what the page renders.
 *
 * The cursor is opaque: the page never builds one, it only replays
 * the `next_cursor` it was given. A page that says `has_more` but
 * sends no `next_cursor` cannot be advanced, so `canLoadMore` is
 * false rather than a button that would refetch the first page and
 * render the same rows again.
 */
export function jobPageState(pages: readonly JobListResponse[]): {
  items: JobSummary[];
  hasMore: boolean;
  nextCursor: string | null;
  canLoadMore: boolean;
} {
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
 * The jobs list, paginated by the cursor the API hands back.
 *
 * The filters the API understands travel in the query key, so changing
 * one starts a fresh list rather than appending to the old one. The
 * filters the API does not support (remote type, salary floor) are
 * applied by the page over the pages it holds, and are therefore not
 * in the key.
 *
 * `keepPreviousData` is what keeps the list on screen while a new
 * filter is fetched. Without it a keystroke in the search box blanks
 * the whole page into a first-load spinner — and, worse, unmounts the
 * filter the candidate is still typing into.
 */
export function useJobPages(
  filters: JobFilters,
  pageSize: number,
  enabled = true,
  settingsVersion = "",
) {
  const query = useInfiniteQuery({
    queryKey: [
      ...jobKeys.list({ ...jobQueryParams(filters), limit: String(pageSize) }),
      settingsVersion,
    ],
    queryFn: ({ pageParam }) =>
      api.listJobs({ ...jobListRequest(filters, pageParam), limit: String(pageSize) }),
    enabled: enabled && validSalaryFilter(filters) && validResidenceFilter(filters),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor,
    placeholderData: keepPreviousData,
    staleTime: RESOURCE_STALE_MS,
  });
  return { ...query, pages: query.data?.pages ?? [] };
}

/**
 * Record that a posting does not interest the candidate.
 *
 * This is server state, not a view filter: the decision has its own
 * endpoint, so a dismissal survives a reload and the listing and the
 * dashboard's recommendations stop offering the posting. The mutation
 * commits to the server and then invalidates the reads that honour it —
 * no optimistic removal, because a card that vanishes and then comes
 * back on a failure would be a lie about what the candidate asked for.
 */
export function useMarkNotInterested() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ jobId, reason }: { jobId: string; reason?: string }) =>
      api.markNotInterested(jobId, reason),
    onSuccess: (_stored, variables) => {
      void client.invalidateQueries({ queryKey: ["jobs"] });
      void client.invalidateQueries({ queryKey: ["dashboard-summary"] });
      void client.invalidateQueries({ queryKey: jobKeys.detail(variables.jobId) });
    },
  });
}

/**
 * Undo a dismissal, which is what puts the posting back.
 *
 * Undoing a decision that was never made answers "not interested:
 * false" rather than failing: the endpoint is a toggle a candidate may
 * fire twice, exactly like the shortlist.
 */
export function useClearNotInterested() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (jobId: string) => api.clearNotInterested(jobId),
    onSuccess: (_stored, jobId) => {
      void client.invalidateQueries({ queryKey: ["jobs"] });
      void client.invalidateQueries({ queryKey: ["dashboard-summary"] });
      void client.invalidateQueries({ queryKey: jobKeys.detail(jobId) });
    },
  });
}

/** Shortlist a posting. The response is the stored status, not the request. */
export function useShortlistJob() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (jobId: string) => api.shortlistJob(jobId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["jobs"] });
      void client.invalidateQueries({ queryKey: ["dashboard-summary"] });
    },
  });
}

/** Drop a shortlist. The posting keeps whatever status it had. */
export function useUnshortlistJob() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (jobId: string) => api.unshortlistJob(jobId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["jobs"] });
      void client.invalidateQueries({ queryKey: ["dashboard-summary"] });
    },
  });
}

/**
 * Create an application and its plan for a posting.
 *
 * `PREPARE_ONLY` is the mode this button always uses: preparing is
 * what the candidate asked for, and nothing here can submit.
 */
export function usePrepareApplication() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (job: JobSummary) =>
      api.prepareApplication({
        job_id: job.id,
        url: job.apply_url ?? job.url,
        mode: "PREPARE_ONLY",
        idempotency_key: `prepare:${job.id}`,
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["applications"] });
    },
  });
}

/** What one auto-fill call was asked to do. */
export interface AutoFillRequest {
  job: JobSummary;
  /**
   * Fill the form, screenshot the review page, and stop there. The run ends
   * in `DRY_RUN_COMPLETED`, so the submit button stays shut: nothing was
   * sent to the employer. Off by default, so an auto-fill that says nothing
   * behaves exactly as it always did.
   */
  dryRun?: boolean;
}

/**
 * Let the browser fill a job application and stop at its review screen.
 * The mode permits a later, explicit submission by the candidate; this
 * mutation itself never calls the submit endpoint.
 *
 * `dryRun` carries the candidate's choice for this one call rather than a
 * preference, so one candidate's dry run cannot change what anybody else's
 * auto-fill does.
 */
export function useAutoFillApplication() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ job, dryRun = false }: AutoFillRequest) => {
      const prepared = await api.prepareApplication({
        job_id: job.id,
        url: job.apply_url ?? job.url,
        mode: "REVIEW_AND_SUBMIT",
        idempotency_key: `auto-fill:${job.id}`,
      });
      return api.startApplication(
        prepared.application_id,
        dryRun ? { dry_run: true } : undefined,
      );
    },
    onSuccess: (application) => {
      void client.invalidateQueries({ queryKey: ["applications"] });
      void client.invalidateQueries({
        queryKey: ["application", application.application_id],
      });
      void client.invalidateQueries({ queryKey: ["dashboard-summary"] });
    },
  });
}
