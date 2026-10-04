/**
 * The placeholder page every not-yet-built route renders.
 *
 * It is a real page, not a blank screen: loading, error and
 * empty states, plus the readiness banner that names any
 * unhealthy dependency. F2–F7 replace these placeholders with
 * the real pages; the states and the banner carry over.
 */

import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "@/components/layout/PageStates";
import { PageHeader } from "@/components/layout/AppShell";
import type { ReadinessResponse } from "@/lib/api";
import type { UseQueryOptions } from "@tanstack/react-query";

interface PlaceholderPageProps {
  readonly title: string;
  readonly description: string;
  readonly emptyTitle: string;
  readonly emptyDescription: string;
  readonly useQuery: (
    options?: Partial<UseQueryOptions<ReadinessResponse>>,
  ) => {
    data: ReadinessResponse | undefined;
    isPending: boolean;
    error: unknown;
  };
}

export function PlaceholderPage({
  title,
  description,
  emptyTitle,
  emptyDescription,
  useQuery,
}: PlaceholderPageProps) {
  const { data, isPending, error } = useQuery();
  const anyUnhealthy = data?.dependencies.some((d) => !d.healthy) ?? false;

  return (
    <>
      <PageHeader title={title} description={description} />
      {isPending ? <LoadingState label={`Loading ${title.toLowerCase()}`} /> : null}
      {error ? <ErrorState error={error} /> : null}
      {!isPending && !error && anyUnhealthy ? (
        <div
          role="status"
          className="mb-4 rounded-lg border border-status-action bg-status-action-surface p-4 text-sm"
        >
          A service is unavailable:{" "}
          {data?.dependencies
            .filter((d) => !d.healthy)
            .map((d) => d.name)
            .join(", ")}
          . Start it with <code>make up</code>.
        </div>
      ) : null}
      {!isPending && !error ? (
        <EmptyState title={emptyTitle} description={emptyDescription} />
      ) : null}
    </>
  );
}
