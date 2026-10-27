/** Candidate-owned application projection; submitted dates come from receipt evidence. */

import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link, useNavigate, useRouterState } from "@tanstack/react-router";

import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { WorkItems } from "@/features/work/WorkItems";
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
import { api, type ApplicationSummary } from "@/lib/api";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";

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
  "BLOCKED",
  "DISCOVERED",
  "PREPARING",
  "PLANNING",
  "GATHERING_CONTEXT",
  "GENERATING_ANSWERS",
  "VALIDATING",
  "DRY_RUN_COMPLETED",
  "DUPLICATE",
  "EXPIRED",
  "USER_DECLINED",
] as const;

export function ApplicationsPage() {
  const navigate = useNavigate();
  const search = useRouterState({ select: (state) => state.location.searchStr });
  const params = new URLSearchParams(search);
  const statusFilter = params.get("status") ?? "all";
  const sort = params.get("sort") ?? "attention";
  const changeFilters = (status: string, order: string) =>
    void navigate({
      to: "/applications",
      search: {
        ...Object.fromEntries(params),
        status: status === "all" ? undefined : status,
        sort: order,
      },
    });
  const setStatusFilter = (status: string) => changeFilters(status, sort);
  const setSort = (order: string) => changeFilters(statusFilter, order);
  const [confirmationId, setConfirmationId] = useState<string | null>(null);
  const { data, isPending, error, isFetchingNextPage, fetchNextPage } =
    useApplicationPages({
      sort,
      ...(statusFilter === "all" ? {} : { status: statusFilter }),
      ...(params.get("job_id") ? { job_id: params.get("job_id")! } : {}),
      ...(params.get("company") ? { company: params.get("company")! } : {}),
    });

  const { items, hasMore, canLoadMore } = useMemo(
    () => applicationPageState(data?.pages ?? []),
    [data],
  );
  const visible = items;

  return (
    <>
      <PageHeader
        title="Applications"
        description="Every application, its status, and the answers awaiting your review."
      />
      <WorkItems />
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
          <div className="flex flex-wrap items-start gap-4">
            <StatusFilter value={statusFilter} onChange={setStatusFilter} />
            <label className="mb-4 block text-sm font-medium">
              Sort applications
              <select
                aria-label="Sort applications"
                value={sort}
                onChange={(event) => setSort(event.target.value)}
                className="mt-1 block min-h-10 rounded border border-border bg-canvas px-3"
              >
                <option value="attention">Needs attention first</option>
                <option value="activity">Latest activity</option>
                <option value="submitted">Submission date</option>
              </select>
            </label>
          </div>
          <div className="rounded-lg border border-border-subtle">
            <Table className="block md:table">
              <TableHeader className="sr-only md:not-sr-only md:table-header-group">
                <TableRow>
                  <TableHead>Job / Employer</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Last activity</TableHead>
                  <TableHead>Next action</TableHead>
                  <TableHead>Submission date</TableHead>
                  <TableHead>
                    <span className="sr-only">Actions</span>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody className="block md:table-row-group">
                {visible.map((item) => (
                  <ApplicationRow
                    key={item.id}
                    item={item}
                    onConfirmation={setConfirmationId}
                  />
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
      {confirmationId ? (
        <ConfirmationDialog
          applicationId={confirmationId}
          onClose={() => setConfirmationId(null)}
        />
      ) : null}
    </>
  );
}

function ApplicationRow({
  item,
  onConfirmation,
}: {
  item: ApplicationSummary;
  onConfirmation: (id: string) => void;
}) {
  const stage =
    item.stage ??
    (item.status === "SUBMITTED" && !item.submitted_at
      ? "SUBMISSION_UNCERTAIN"
      : item.status);
  const action = item.next_action ?? "View application";
  const explanation = candidateAction(stage);
  const cell = "block min-w-0 whitespace-normal break-words md:table-cell";
  return (
    <TableRow className="grid grid-cols-1 md:table-row">
      <TableCell className={cell}>
        <p className="font-semibold">{item.job_title ?? "Posting unavailable"}</p>
        {item.company ? <p className="text-secondary">{item.company}</p> : null}
        <details className="mt-1 text-xs text-secondary">
          <summary className="cursor-pointer">Details</summary>
          <p>
            Created: <time dateTime={item.created_at}>{formatDate(item.created_at)}</time>
          </p>
          <p>
            {formatMode(item.mode)} · Attempt {item.attempt}
          </p>
          <p className="break-all">Application {item.id}</p>
        </details>
      </TableCell>
      <TableCell className={cell}>
        <StatusBadge status={statusTone(stage)}>{formatStatus(stage)}</StatusBadge>
      </TableCell>
      <TableCell className={cell}>
        <p className="text-xs text-secondary">
          {item.last_activity_kind ?? "Application updated"}
        </p>
        <time dateTime={item.last_activity_at ?? item.updated_at}>
          {formatDate(item.last_activity_at ?? item.updated_at)}
        </time>
      </TableCell>
      <TableCell className={cell}>
        {explanation ? <p>{explanation}</p> : null}
        {item.blocked_reason ? (
          <p className="text-status-danger">{item.blocked_reason}</p>
        ) : null}
      </TableCell>
      <TableCell className={cell}>
        {stage === "SUBMITTED" && item.submitted_at ? (
          <time dateTime={item.submitted_at}>{formatDate(item.submitted_at)}</time>
        ) : (
          "Not submitted"
        )}
      </TableCell>
      <TableCell className={cell}>
        {stage === "SUBMITTED" && item.submitted_at ? (
          <button
            type="button"
            className="min-h-10 text-status-info underline"
            onClick={() => onConfirmation(item.id)}
          >
            {action}
          </button>
        ) : (
          <Link
            to={`/applications/${item.id}/review` as never}
            className="inline-flex min-h-10 items-center text-sm font-medium text-status-info underline-offset-4 hover:underline"
          >
            {action}
          </Link>
        )}
      </TableCell>
    </TableRow>
  );
}

function ConfirmationDialog({
  applicationId,
  onClose,
}: {
  applicationId: string;
  onClose: () => void;
}) {
  const receipt = useQuery({
    queryKey: ["application-confirmation", applicationId],
    queryFn: () => api.getApplicationConfirmation(applicationId),
    retry: false,
  });
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Submission confirmation</DialogTitle>
          <DialogDescription>Stored employer confirmation evidence</DialogDescription>
        </DialogHeader>
        {receipt.isPending ? (
          <LoadingState label="Loading confirmation" />
        ) : receipt.error ? (
          <ErrorState error={receipt.error} />
        ) : receipt.data ? (
          <>
            <p>{receipt.data.text}</p>
            <time dateTime={receipt.data.captured_at}>
              {new Date(receipt.data.captured_at).toLocaleString()}
            </time>
            <p className="break-all">{receipt.data.url}</p>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

/** Status choices filter the full owned dataset on the server. Counts are omitted. */
function StatusFilter({
  value,
  onChange,
}: {
  value: string;
  onChange: (status: string) => void;
}) {
  const options = FILTER_STATUSES;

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
          <SelectItem value="all">All statuses</SelectItem>
          {options.map((status) => (
            <SelectItem key={status} value={status}>
              {formatStatus(status)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}
