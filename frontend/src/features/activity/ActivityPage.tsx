import { useQuery } from "@tanstack/react-query";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { api, type ActivityOperation } from "@/lib/api";

const TOOL_LABELS: Record<string, string> = {
  search_jobs: "Job search",
  verify_job: "Posting check",
  create_campaign: "Search campaign",
  prepare_application: "Application prep",
  fill_application: "Application fill",
  submit_application: "Application submit",
  submit_tailoring: "CV tailoring",
};
const STATE_LABELS: Record<string, string> = {
  queued: "Waiting",
  running: "Running",
  succeeded: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
  uncertain: "Outcome unclear",
};

function progressLine(op: ActivityOperation): string {
  const p = op.progress;
  const parts: string[] = [];
  if (p.query) parts.push(`"${p.query}"`);
  if (p.round !== undefined) parts.push(`round ${p.round}`);
  if (p.qualifying_total !== undefined) {
    parts.push(
      p.target !== undefined
        ? `${p.qualifying_total} of ${p.target} qualifying`
        : `${p.qualifying_total} qualifying`,
    );
  }
  if (p.matches_found !== undefined && p.qualifying_total === undefined) {
    parts.push(`${p.matches_found} matches`);
  }
  return parts.join(" · ");
}

/** What the agent has been doing: its recent operations, refreshed while any is running. */
export function ActivityPage() {
  const feed = useQuery({
    queryKey: ["activity"],
    queryFn: api.activity,
    refetchInterval: (query) =>
      query.state.data?.some((op) => !op.terminal) ? 4_000 : 30_000,
  });
  if (feed.isPending) return <LoadingState label="Loading activity" />;
  if (feed.isError) return <ErrorState error={feed.error} />;
  const rows = feed.data;
  return (
    <div className="space-y-4">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Activity</h1>
        <p className="mt-1 text-sm text-secondary">
          What your agent has run lately, newest first.
        </p>
      </header>
      {rows.length === 0 ? (
        <EmptyState
          title="Nothing yet"
          description="Searches and other work your agent starts show up here."
        />
      ) : (
        <ul className="space-y-2" aria-label="Recent operations">
          {rows.map((op) => (
            <li
              key={op.operation_id}
              className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border-subtle p-3"
            >
              <span>
                <span className="font-medium">{TOOL_LABELS[op.tool] ?? op.tool}</span>
                {progressLine(op) ? (
                  <span className="text-secondary"> · {progressLine(op)}</span>
                ) : null}
              </span>
              <span className="text-sm">
                <span>{STATE_LABELS[op.state] ?? op.state}</span>
                {op.error_code ? (
                  <span className="text-secondary"> ({op.error_code})</span>
                ) : null}
                <time className="ml-3 text-secondary" dateTime={op.updated_at}>
                  {new Date(op.updated_at).toLocaleString()}
                </time>
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
