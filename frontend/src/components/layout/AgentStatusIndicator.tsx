/**
 * Agent status indicator.
 *
 * Status is never conveyed by colour alone: each state renders a distinct glyph
 * *and* a text label, so the component still reads correctly in monochrome and
 * to a screen reader.
 */

import { useEventStream } from "@/lib/events";

export type AgentState = "idle" | "running" | "needs-attention" | "paused";

const PRESENTATION: Record<
  AgentState,
  { glyph: string; label: string; className: string }
> = {
  idle: { glyph: "○", label: "Idle", className: "text-status-neutral" },
  running: { glyph: "◐", label: "Running", className: "text-status-progress" },
  "needs-attention": {
    glyph: "▲",
    label: "Needs your input",
    className: "text-status-action",
  },
  paused: { glyph: "❙❙", label: "Paused", className: "text-status-uncertain" },
};

export function AgentStatusIndicator() {
  const { state, lastEvent } = useEventStream();

  const agentState: AgentState =
    state === "reconnecting"
      ? "paused"
      : lastEvent?.name === "application.needs_input"
        ? "needs-attention"
        : lastEvent
          ? "running"
          : "idle";

  const presentation = PRESENTATION[agentState];

  return (
    <p
      className="flex items-center gap-2 text-sm"
      // Announce changes only; a re-render must not re-read the status.
      aria-live="polite"
    >
      <span aria-hidden="true" className={presentation.className}>
        {presentation.glyph}
      </span>
      <span className="text-secondary">Agent:</span>
      <span className="font-medium">{presentation.label}</span>
      {state === "reconnecting" ? (
        <span className="text-xs text-muted">(reconnecting)</span>
      ) : null}
    </p>
  );
}
