/**
 * TanStack Query hooks.
 *
 * `QUERY_DEFAULTS` is the single, deliberate statement of
 * the query policy, consumed by both the `QueryClient`
 * in `main.tsx` and every hook below:
 *
 *  - `refetchOnWindowFocus: false` — this is a single
 *    local user on a loopback API; refetching on every
 *    focus event buys nothing and only adds noise.
 *  - `retry: 1` — one retry absorbs a loopback hiccup
 *    without hanging the UI on a stopped API.
 *  - `staleTime` is long per resource: discovery results
 *    and applications change on their own schedule, not
 *    on every navigation. Readiness is the exception —
 *    it is polled, because a stopped Docker daemon is
 *    the single most common cause of "the app is broken".
 */

import { useQuery, type UseQueryOptions } from "@tanstack/react-query";

import { api, type ReadinessResponse } from "@/lib/api";

export const queryKeys = {
  readiness: ["readiness"] as const,
  jobs: (params?: Record<string, string>) => ["jobs", params ?? {}] as const,
  applications: (params?: Record<string, string>) =>
    ["applications", params ?? {}] as const,
  answers: (id: string) => ["application-answers", id] as const,
  dashboard: ["dashboard-summary"] as const,
};

/** The deliberate query defaults (see the module comment). */
export const QUERY_DEFAULTS = {
  refetchOnWindowFocus: false,
  retry: 1,
} as const;

const READINESS_STALE_MS = 5_000;
const RESOURCE_STALE_MS = 30_000;

export function useReadiness(options?: Partial<UseQueryOptions<ReadinessResponse>>) {
  return useQuery({
    queryKey: queryKeys.readiness,
    queryFn: () => api.readiness(),
    // Readiness is the one thing that changes on its own.
    refetchInterval: READINESS_STALE_MS,
    staleTime: READINESS_STALE_MS,
    ...QUERY_DEFAULTS,
    ...options,
  });
}

export function useJobs(params?: Record<string, string>) {
  return useQuery({
    queryKey: queryKeys.jobs(params),
    queryFn: () => api.listJobs(params),
    staleTime: RESOURCE_STALE_MS,
    ...QUERY_DEFAULTS,
  });
}

export function useApplications(params?: Record<string, string>) {
  return useQuery({
    queryKey: queryKeys.applications(params),
    queryFn: () => api.listApplications(params),
    staleTime: RESOURCE_STALE_MS,
    ...QUERY_DEFAULTS,
  });
}
