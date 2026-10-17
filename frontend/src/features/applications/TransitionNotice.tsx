/**
 * What a candidate-requested transition produced (spec §44, §53).
 *
 * One component for both views that offer skip, fail or retry, because
 * the one thing they must not disagree about is the meaning of the
 * answer. In particular `changed: false` is rendered as its own
 * headline - "already skipped, so nothing changed" - and never as a
 * failure: nothing was refused and nothing went wrong, and painting a
 * double-clicked button red would teach the candidate that pressing it
 * twice is dangerous.
 *
 * The status shown is the one the backend returned. This component has
 * no opinion about what the status *should* be, so it cannot invent
 * one.
 */

import { StatusBadge } from "@/components/ui/status-badge";

import { formatStatus, statusTone, type TransitionNotice } from "./types";

export function TransitionOutcome({ notice }: { notice: TransitionNotice | null }) {
  if (notice === null) return null;
  // `role="status"` rather than `role="alert"`: the answer is a
  // report, and an unchanged one is not an interruption. The screen
  // reader is told either way; it is only told not to interrupt.
  return (
    <div
      role="status"
      aria-label="Transition result"
      className={`mt-3 rounded-lg border p-3 text-sm ${
        notice.changed
          ? "border-status-success bg-raised"
          : "border-border-subtle bg-raised"
      }`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-semibold">{notice.title}</p>
        <StatusBadge status={statusTone(notice.status)}>
          {formatStatus(notice.status)}
        </StatusBadge>
      </div>
      <p className="mt-1">{notice.detail}</p>
      {notice.changed ? null : (
        <p className="mt-1 text-xs text-secondary">
          This was the idempotent answer: the application was already in that status, so
          nothing was written and no second attempt was recorded.
        </p>
      )}
    </div>
  );
}

/**
 * A refusal in the backend's own words.
 *
 * A 422 carries a detail that names the status or the mode it refused
 * on, and replacing it with "Something went wrong" would throw away the
 * only part the candidate could act on. A network drop is the one case
 * with nothing to quote, and the caller says so rather than inventing a
 * reason the backend never gave.
 */
export function TransitionRefusal({ detail }: { detail: string }) {
  return (
    <div
      role="alert"
      className="mt-3 rounded-lg border border-status-danger bg-status-danger-surface p-3 text-sm"
    >
      <p className="font-semibold">The server refused that request</p>
      <p className="mt-1">{detail}</p>
    </div>
  );
}
