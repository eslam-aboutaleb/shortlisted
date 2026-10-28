import { useEffect } from "react";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ActionableWorkItem } from "@/lib/api";
import { useEventStream } from "@/lib/events";

const LABELS: Record<ActionableWorkItem["kind"], string> = {
  NEEDS_ANSWER: "Answer question",
  REQUIRES_BROWSER_TAKEOVER: "Continue in browser",
  REVIEW_READY: "Review application",
  SUBMISSION_UNCERTAIN: "Check submission",
  RUN_FAILED: "Review failure",
};
const WORK_EVENTS = new Set([
  "application.needs_input",
  "application.interrupted",
  "application.status_changed",
  "application.resumed",
  "application.answer_updated",
  "application.confirmed",
]);

export function useWorkItems() {
  return useInfiniteQuery({
    queryKey: ["work-items"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) =>
      api.workItems(pageParam ? { cursor: pageParam, limit: "10" } : { limit: "10" }),
    getNextPageParam: (last) => (last.has_more ? last.next_cursor : undefined),
    staleTime: 15_000,
    refetchInterval: 30_000,
  });
}

/** Transport events invalidate persisted state; they never create notifications. */
export function AttentionIndicator() {
  const query = useWorkItems();
  const client = useQueryClient();
  useEventStream({
    onEvent: (event) => {
      if (WORK_EVENTS.has(event.name))
        void client.invalidateQueries({ queryKey: ["work-items"] });
    },
  });
  useEffect(
    () =>
      client.getMutationCache().subscribe((event) => {
        if (event.type === "updated" && event.action.type === "success") {
          void client.invalidateQueries({ queryKey: ["work-items"] });
        }
      }),
    [client],
  );
  const first = query.data?.pages[0]?.items?.[0];
  const count = query.data?.pages[0]?.open_count ?? 0;
  if (!first || count === 0) return null;
  const label =
    count === 1 ? "1 item needs your review" : `${count} items need your review`;
  return (
    <div aria-live="polite" role="status">
      <a
        className="rounded-md border border-border px-3 py-2 text-sm font-medium"
        href={first.action_url}
        title={`${first.job_title ?? "Application"} · ${first.company ?? "Employer not recorded"}`}
      >
        {label}
      </a>
    </div>
  );
}

export function WorkItems() {
  const query = useWorkItems();
  const items = [
    ...new Map(
      query.data?.pages.flatMap((page) => page.items).map((item) => [item.id, item]) ??
        [],
    ).values(),
  ];
  if (!items.length) return null;
  return (
    <section
      aria-label="Needs your review"
      className="mb-6 rounded-xl border border-border p-4"
    >
      <h2 className="font-semibold">Needs your review</h2>
      <ul className="mt-2 space-y-3">
        {items.map((item) => (
          <li key={item.id} className="flex flex-wrap items-center justify-between gap-3">
            <span>
              {item.job_title ?? "Application"} ·{" "}
              {item.company ?? "Employer not recorded"}
            </span>
            <a
              href={item.action_url}
              className="rounded-md border border-border px-3 py-2 text-sm font-medium"
            >
              {LABELS[item.kind]}
            </a>
          </li>
        ))}
      </ul>
      {query.hasNextPage ? (
        <button
          className="mt-3 rounded-md border border-border px-3 py-2 text-sm"
          disabled={query.isFetchingNextPage}
          onClick={() => void query.fetchNextPage()}
        >
          {query.isFetchingNextPage ? "Loading review items…" : "More review items"}
        </button>
      ) : null}
    </section>
  );
}
