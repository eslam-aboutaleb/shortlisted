/**
 * Status badge (plan F1, Task 4).
 *
 * A status is conveyed by a token colour *and* an
 * always-rendered text label — never by colour alone.
 * The status set is the project's status tokens
 * (`--status-*` in `tokens.css`); each maps to the
 * text token that carries it.
 */

import { cn } from "@/lib/utils";

export type StatusBadgeStatus =
  | "neutral"
  | "info"
  | "progress"
  | "ready"
  | "action"
  | "success"
  | "uncertain"
  | "danger";

/** The text token that carries each status. */
const STATUS_TEXT: Record<StatusBadgeStatus, string> = {
  neutral: "text-secondary",
  info: "text-status-info",
  progress: "text-status-progress",
  ready: "text-status-ready",
  action: "text-status-action",
  success: "text-status-success",
  uncertain: "text-status-uncertain",
  danger: "text-status-danger",
};

const STATUS_DOT: Record<StatusBadgeStatus, string> = {
  neutral: "bg-status-neutral",
  info: "bg-status-info",
  progress: "bg-status-progress",
  ready: "bg-status-ready",
  action: "bg-status-action",
  success: "bg-status-success",
  uncertain: "bg-status-uncertain",
  danger: "bg-status-danger",
};

export function StatusBadge({
  status,
  children,
  className,
}: {
  status: StatusBadgeStatus;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border border-border-subtle bg-canvas px-2.5 py-1 text-xs font-medium leading-none",
        STATUS_TEXT[status],
        className,
      )}
    >
      <span
        aria-hidden="true"
        className={`h-1.5 w-1.5 rounded-full ${STATUS_DOT[status]}`}
      />
      {children}
    </span>
  );
}
