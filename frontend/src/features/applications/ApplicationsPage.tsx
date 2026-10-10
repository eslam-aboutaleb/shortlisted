/**
 * Applications list (spec §34, §75).
 *
 * The candidate's applications, newest first, with the status that
 * names where each one stands — never colour alone — and a status
 * filter that narrows the page the candidate is already looking at.
 * Every state a page can be in is rendered: loading, empty, and an
 * error that names its reason rather than apologising.
 *
 * The list is paginated by the cursor the API hands back. One page
 * used to be rendered as though it were the whole list, so a
 * candidate with more applications than one page silently lost the
 * older ones with nothing on screen to say so; `has_more` and the
 * load-more control are what make that boundary visible.
 *
 * The list endpoint returns the application summary; job
 * detail (company, title, salary, fit) arrives with the
 * jobs API, so those columns are deliberately
 * absent rather than guessed at.
 */

import { useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";

import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { PageHeader } from "@/components/layout/AppShell";
import { StatusBadge } from "@/components/ui/status-badge";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { ApplicationSummary } from "@/lib/api";

import { candidateAction, formatMode, formatStatus, statusTone } from "./types";
import { applicationPageState, useApplicationPages } from "./queries";

/** "2026-10-03T09:00:00Z" -> "Oct 3, 2026". */
function formatDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

/** The statuses the filter offers, in lifecycle order. */
const FILTER_STATUSES = [
  "READY_FOR_REVIEW",
  "SUBMITTING",
  "SUBMITTED",
  "SUBMISSION_UNCERTAIN",
  "FAILED",
  "REJECTED",
  "SKIPPED",
] as const;

export function ApplicationsPage() {
  const { data, isPending, error, isFetchingNextPage, fetchNextPage } =
    useApplicationPages();
  const [statusFilter, setStatusFilter] = useState<string>("all");

  const { items, hasMore, canLoadMore } = useMemo(
    () => applicationPageState(data?.pages ?? []),
    [data],
  );
  const visible = useMemo(
    () =>
      statusFilter === "all"
        ? items
        : items.filter((item) => item.status === statusFilter),
    [items, statusFilter],
  );
  const counts = useMemo(() => {
    const byStatus = new Map<string, number>();
    for (const item of items) {
      byStatus.set(item.status, (byStatus.get(item.status) ?? 0) + 1);
    }
    return byStatus;
  }, [items]);

  return (
    <>
      <PageHeader
        title="Applications"
        description="Every application, its status, and the answers awaiting your review."
      />
      {isPending ? <LoadingState label="Loading applications" /> : null}
      {error ? <ErrorState error={error} /> : null}
      {!isPending && !error && items.length === 0 ? (
        <EmptyState
          title="No applications"
          description="Applications are prepared to READY_FOR_REVIEW first. Nothing is ever submitted without you clicking Submit."
        />
      ) : null}
      {!isPending && !error && items.length > 0 ? (
        <>
          <StatusFilter value={statusFilter} counts={counts} onChange={setStatusFilter} />
          <div className="rounded-lg border border-border-subtle">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Status</TableHead>
                  <TableHead>Mode</TableHead>
                  <TableHead>Attempt</TableHead>
                  <TableHead>Applied</TableHead>
                  <TableHead>Updated</TableHead>
                  <TableHead>Reason or next step</TableHead>
                  <TableHead>
                    <span className="sr-only">Actions</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {visible.map((item) => (
                  <ApplicationRow key={item.id} item={item} />
                ))}
              </TableBody>
            </Table>
          </div>
          {visible.length === 0 ? (
            <p className="mt-4 text-sm text-secondary" role="status">
              No applications with status{" "}
              {statusFilter === "all" ? "any" : formatStatus(statusFilter)}.
            </p>
          ) : null}
          {/*
            The page boundary, said out loud. A list that stops without
            a boundary looks like the whole list; `has_more` with no
            cursor to advance on is a different problem and is named as
            one rather than hidden behind a button that would refetch
            the first page.
          */}
          {hasMore && canLoadMore ? (
            <div className="mt-4">
              <button
                type="button"
                onClick={() => void fetchNextPage()}
                disabled={isFetchingNextPage}
                className="rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-surface-hover disabled:opacity-50"
              >
                {isFetchingNextPage ? "Loading more" : "Load more applications"}
              </button>
            </div>
          ) : null}
          {hasMore && !canLoadMore ? (
            <p className="mt-4 text-sm text-secondary" role="status">
              There are more applications, but the API sent no cursor to read the next
              page with, so they cannot be loaded here.
            </p>
          ) : null}
        </>
      ) : null}
    </>
  );
}

function ApplicationRow({ item }: { item: ApplicationSummary }) {
  const action = candidateAction(item.status);
  return (
    <TableRow>
      <TableCell>
        <StatusBadge status={statusTone(item.status)}>
          {formatStatus(item.status)}
        </StatusBadge>
      </TableCell>
      <TableCell>{formatMode(item.mode)}</TableCell>
      <TableCell>{item.attempt}</TableCell>
      <TableCell>{formatDate(item.created_at)}</TableCell>
      <TableCell>{formatDate(item.updated_at)}</TableCell>
      <TableCell>
        {action ? (
          <span className="block">
            {action}
            {item.blocked_reason ? (
              <span className="mt-1 block text-status-danger">{item.blocked_reason}</span>
            ) : null}
          </span>
        ) : item.blocked_reason ? (
          <span className="text-status-danger">{item.blocked_reason}</span>
        ) : (
          <span aria-label="No blocking reason">—</span>
        )}
      </TableCell>
      <TableCell>
        <Link
          to={`/applications/${item.id}/review` as never}
          className="text-sm font-medium text-status-info underline-offset-4 hover:underline"
        >
          Review {item.id}
        </Link>
      </TableCell>
    </TableRow>
  );
}

/**
 * The status filter. The project's own `Select`, so the
 * widget is a real combobox: arrow-key navigation, focus
 * management and the selected option announced come from
 * the primitive rather than from hand-written key handling.
 * Filtering is client-side - the page already holds every
 * application of the current page - so choosing a status
 * does not refetch.
 */
function StatusFilter({
  value,
  counts,
  onChange,
}: {
  value: string;
  counts: Map<string, number>;
  onChange: (status: string) => void;
}) {
  const options = useMemo(
    () =>
      FILTER_STATUSES.filter(
        (status) => (counts.get(status) ?? 0) > 0 || status === value,
      ),
    [counts, value],
  );
  const total = useMemo(() => {
    let sum = 0;
    for (const count of counts.values()) sum += count;
    return sum;
  }, [counts]);

  return (
    <div className="mb-4 w-64">
      <label
        htmlFor="applications-status-filter"
        className="mb-1 block text-sm font-medium"
      >
        Filter by status
      </label>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger id="applications-status-filter">
          <SelectValue placeholder="All statuses" />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="all">{`All statuses (${total})`}</SelectItem>
          {options.map((status) => (
            <SelectItem key={status} value={status}>
              {`${formatStatus(status)} (${counts.get(status) ?? 0})`}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}
