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
const STATUS_TEXT: Record<
  StatusBadgeStatus,
  string
> = {
  neutral: "text-secondary",
  info: "text-status-info",
  progress: "text-status-progress",
  ready: "text-status-ready",
  action: "text-status-action",
  success: "text-status-success",
  uncertain: "text-status-uncertain",
  danger: "text-status-danger",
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
        "inline-flex items-center rounded-md border border-border px-2 py-0.5 text-xs font-medium",
        STATUS_TEXT[status],
        className,
      )}
    >
      {children}
    </span>
  );
}
