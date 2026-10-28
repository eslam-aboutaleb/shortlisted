import { useState } from "react";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  Eye,
  RefreshCw,
} from "@/components/ui/icons";
import type { ActivityItem, ActivityMilestone } from "./types";

interface ActivityGroupProps {
  items: ActivityItem[];
  onOpenJob?: (jobId: string) => void;
  onOpenApplication?: (applicationId: string) => void;
  onRetryItem?: (itemId: string) => void;
  onSkipItem?: (itemId: string) => void;
}

const MILESTONE_LABELS: Record<ActivityMilestone, string> = {
  searching: "Searching Jobs",
  eligibility: "Checking Eligibility",
  preparing: "Preparing Applications",
  filling: "Filling Forms",
  waiting_for_input: "Waiting for Input",
  submitting: "Submitting",
  confirmed: "Confirmed Receipts",
};

export function ActivityGroup({
  items,
  onOpenJob,
  onOpenApplication,
  onRetryItem,
  onSkipItem,
}: ActivityGroupProps) {
  const [collapsed, setCollapsed] = useState(false);

  // Derive counts purely from authoritative items
  const confirmedCount = items.filter(
    (i) => i.milestone === "confirmed" && i.status === "succeeded",
  ).length;
  const inProgressCount = items.filter(
    (i) => i.status === "running" || i.status === "queued",
  ).length;
  const blockedCount = items.filter(
    (i) => i.status === "blocked" || i.milestone === "waiting_for_input",
  ).length;
  const failedCount = items.filter((i) => i.status === "failed").length;

  return (
    <div
      role="region"
      aria-label="Activity progress group"
      className="rounded-xl border border-border-subtle bg-canvas shadow-2xs my-3 overflow-hidden"
    >
      {/* Group Summary Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 bg-surface-sunken/60 px-4 py-2.5 border-b border-border-subtle">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold text-primary">Run Activity</span>
          <span className="text-[11px] text-secondary">
            ({items.length} operation{items.length === 1 ? "" : "s"})
          </span>
          <div className="flex items-center gap-1.5 ml-2 text-[11px]">
            {confirmedCount > 0 ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-status-success/10 px-2 py-0.5 font-medium text-status-success">
                <Check className="size-3" /> {confirmedCount} Confirmed
              </span>
            ) : null}
            {inProgressCount > 0 ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-accent-subtle px-2 py-0.5 font-medium text-accent">
                {inProgressCount} In Progress
              </span>
            ) : null}
            {blockedCount > 0 ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-status-action/10 px-2 py-0.5 font-medium text-status-action">
                {blockedCount} Waiting Input
              </span>
            ) : null}
            {failedCount > 0 ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-status-danger/10 px-2 py-0.5 font-medium text-status-danger">
                {failedCount} Blocked/Failed
              </span>
            ) : null}
          </div>
        </div>

        <button
          type="button"
          onClick={() => setCollapsed((c) => !c)}
          aria-expanded={!collapsed}
          className="flex items-center gap-1 text-xs text-secondary hover:text-primary"
        >
          {collapsed ? "Expand" : "Collapse"}
          {collapsed ? (
            <ChevronDown className="size-3.5" />
          ) : (
            <ChevronUp className="size-3.5" />
          )}
        </button>
      </div>

      {/* Activity List */}
      {!collapsed ? (
        <ul className="divide-y divide-border-subtle text-xs" role="list">
          {items.map((item) => (
            <li
              key={item.id}
              className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 hover:bg-surface-sunken/40 transition"
            >
              <div className="flex items-start gap-2.5 min-w-0">
                <StatusDot status={item.status} />
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-medium text-primary">
                      {item.job_title
                        ? `${item.job_title} @ ${item.company}`
                        : item.summary}
                    </span>
                    <span className="text-[10px] uppercase font-mono text-muted-safe px-1.5 py-0.5 rounded bg-surface-sunken">
                      {MILESTONE_LABELS[item.milestone]}
                    </span>
                  </div>
                  {item.error ? (
                    <p className="text-status-danger mt-0.5 text-[11px] flex items-center gap-1">
                      <AlertTriangle className="size-3" /> {item.error}
                    </p>
                  ) : null}
                  <span className="text-[11px] text-muted-safe block mt-0.5">
                    ID: {item.correlation_id} · {item.timestamp}
                    {item.duration_ms ? ` · ${item.duration_ms}ms` : ""}
                  </span>
                </div>
              </div>

              {/* Per-Item Controls */}
              <div className="flex items-center gap-1.5 shrink-0">
                {item.job_id && onOpenJob ? (
                  <button
                    type="button"
                    onClick={() => onOpenJob(item.job_id!)}
                    className="flex items-center gap-1 rounded border border-border px-2 py-1 text-[11px] text-secondary hover:bg-canvas hover:text-primary"
                  >
                    <Eye className="size-3" /> Job
                  </button>
                ) : null}

                {typeof item.receipt?.application_id === "string" && onOpenApplication ? (
                  <button
                    type="button"
                    onClick={() =>
                      onOpenApplication(String(item.receipt?.application_id))
                    }
                    className="flex items-center gap-1 rounded border border-border px-2 py-1 text-[11px] text-secondary hover:bg-canvas hover:text-primary"
                  >
                    Review
                  </button>
                ) : null}

                {item.status === "failed" && onRetryItem ? (
                  <button
                    type="button"
                    onClick={() => onRetryItem(item.id)}
                    className="flex items-center gap-1 rounded border border-border px-2 py-1 text-[11px] text-secondary hover:bg-canvas hover:text-primary"
                  >
                    <RefreshCw className="size-3" /> Retry
                  </button>
                ) : null}

                {(item.status === "blocked" || item.status === "failed") && onSkipItem ? (
                  <button
                    type="button"
                    onClick={() => onSkipItem(item.id)}
                    className="rounded border border-border px-2 py-1 text-[11px] text-muted-safe hover:text-primary"
                  >
                    Skip
                  </button>
                ) : null}
              </div>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function StatusDot({ status }: { status: ActivityItem["status"] }) {
  switch (status) {
    case "succeeded":
      return <span className="mt-1 size-2 rounded-full bg-status-success shrink-0" />;
    case "running":
      return (
        <span className="mt-1 size-2 rounded-full bg-accent animate-ping shrink-0" />
      );
    case "blocked":
      return <span className="mt-1 size-2 rounded-full bg-status-action shrink-0" />;
    case "failed":
      return <span className="mt-1 size-2 rounded-full bg-status-danger shrink-0" />;
    case "cancelled":
      return <span className="mt-1 size-2 rounded-full bg-muted-safe shrink-0" />;
    default:
      return <span className="mt-1 size-2 rounded-full bg-border shrink-0" />;
  }
}
