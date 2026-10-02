/**
 * TanStack Query hooks.
 *
 * `staleTime` is deliberately long: this is a single local user on a loopback
 * API, so aggressive refetching buys nothing and only adds noise. Readiness is
 * the exception - it is polled, because a stopped Docker daemon is the single
 * most common cause of "the app is broken".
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

const READINESS_STALE_MS = 5_000;

export function useReadiness(
  options?: Partial<UseQueryOptions<ReadinessResponse>>,
) {
  return useQuery({
    queryKey: queryKeys.readiness,
    queryFn: () => api.readiness(),
    // Readiness is the one thing that changes on its own.
    refetchInterval: READINESS_STALE_MS,
    staleTime: READINESS_STALE_MS,
    retry: false,
    ...options,
  });
}

export function useJobs(params?: Record<string, string>) {
  return useQuery({
    queryKey: queryKeys.jobs(params),
    queryFn: () => api.listJobs(params),
    staleTime: 30_000,
    retry: 1,
  });
}

export function useApplications(params?: Record<string, string>) {
  return useQuery({
    queryKey: queryKeys.applications(params),
    queryFn: () => api.listApplications(params),
    staleTime: 30_000,
    retry: 1,
  });
}
