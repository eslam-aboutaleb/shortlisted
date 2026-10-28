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
      ? "idle"
      : lastEvent?.name === "application.needs_input"
        ? "needs-attention"
        : lastEvent?.name === "discovery.run_started" ||
            (lastEvent?.name === "application.status_changed" &&
              typeof lastEvent.payload.current === "string" &&
              [
                "PLANNING",
                "GATHERING_CONTEXT",
                "GENERATING_ANSWERS",
                "VALIDATING",
                "PREPARING",
                "SUBMITTING",
              ].includes(lastEvent.payload.current))
          ? "running"
          : "idle";

  const presentation = PRESENTATION[agentState];

  return (
    <p
      className="inline-flex min-h-9 items-center gap-2 rounded-full border border-border-subtle bg-canvas px-3 text-xs shadow-sm sm:text-sm"
      // Announce changes only; a re-render must not re-read the status.
      aria-live="polite"
    >
      <span
        aria-hidden="true"
        className={`flex h-5 w-5 items-center justify-center rounded-full bg-raised text-[0.6875rem] ${presentation.className}`}
      >
        {presentation.glyph}
      </span>
      <span className="text-secondary">Agent: </span>
      <span className="font-medium">{presentation.label}</span>
      {state === "reconnecting" ? (
        <span className="text-xs text-muted">(reconnecting)</span>
      ) : null}
    </p>
  );
}
