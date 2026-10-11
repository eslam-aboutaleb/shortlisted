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
import { jobQueryParams } from "./types";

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
  const hasMore = pages.some((page) => page.has_more);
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
export function useJobPages(filters: JobFilters, pageSize: number) {
  const query = useInfiniteQuery({
    queryKey: jobKeys.list({ ...jobQueryParams(filters), limit: String(pageSize) }),
    queryFn: ({ pageParam }) => api.listJobs(jobListRequest(filters, pageParam)),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor,
    placeholderData: keepPreviousData,
    staleTime: RESOURCE_STALE_MS,
  });
  return { ...query, pages: query.data?.pages ?? [] };
}

/**
 * The postings this browser has skipped, and the action that changes it.
 *
 * Skipping is a judgement about *this view*, not a write: the jobs API
 * has no "skip" endpoint, and `REJECTED` is a status the discovery
 * pipeline's own filters set, not one a candidate can assign from a
 * screen. So the set lives in the query cache — shared by the list and
 * the details screen, and gone on reload — and every surface that
 * offers to skip says so.
 *
 * It is deliberately *not* persisted: writing it anywhere would make
 * "skip" look like something the system remembers about the candidate,
 * which it is not.
 */
const SKIPPED_KEY = ["jobs-skipped"] as const;

export interface SkippedJobs {
  readonly ids: ReadonlySet<string>;
  readonly skip: (jobId: string) => void;
  readonly unskip: (jobId: string) => void;
}

const NO_SKIPS: ReadonlySet<string> = new Set<string>();

export function useSkippedJobs(): SkippedJobs {
  const client = useQueryClient();
  // Subscribed through `useQuery`, not `getQueryData`: a component
  // that only reads the cache is not re-rendered when it changes, so
  // "skip" would update the set and leave the screen showing the
  // posting it was asked to hide.
  const { data } = useQuery({
    queryKey: SKIPPED_KEY,
    queryFn: () => NO_SKIPS,
    initialData: NO_SKIPS,
    staleTime: Infinity,
    gcTime: Infinity,
  });
  const ids = data ?? NO_SKIPS;
  return {
    ids,
    skip: (jobId: string) => client.setQueryData(SKIPPED_KEY, new Set(ids).add(jobId)),
    unskip: (jobId: string) => {
      const next = new Set(ids);
      next.delete(jobId);
      client.setQueryData(SKIPPED_KEY, next);
    },
  };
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
