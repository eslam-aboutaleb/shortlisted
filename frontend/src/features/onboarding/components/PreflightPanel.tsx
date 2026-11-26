/**
 * The honest preflight, shown on the search-definition step.
 *
 * Before the first run the panel names the three things a run actually
 * needs — a CV, at least one target role, and an operational search
 * source — with the specific action each missing one asks for. It never
 * shows a fake "ready": a source status the API could not answer is
 * shown as unverified, and the final word belongs to the search itself,
 * which refuses with its own reason when a source is missing.
 *
 * Ranking capability (the LLM scorer) is deliberately not a check: its
 * absence narrows ranking but does not block discovery, so listing it
 * as a requirement would be a false one.
 */

import { Link } from "@tanstack/react-router";

import type { OnboardingDraft } from "../types";

/** What the deployment's search providers answered, or could not. */
export type SourceStatus = "checking" | "ready" | "missing" | "unknown";

interface PreflightPanelProps {
  readonly draft: OnboardingDraft;
  readonly source: SourceStatus;
  /** Provider reason when the source is missing, for the specific action. */
  readonly sourceReason?: string | null;
}

interface CheckRow {
  readonly id: string;
  readonly state: "ok" | "action" | "pending" | "unknown";
  readonly text: string;
}

const STATE_MARKERS: Record<CheckRow["state"], { mark: string; className: string }> = {
  ok: { mark: "✓", className: "text-status-success-label" },
  action: { mark: "!", className: "text-status-danger-label" },
  pending: { mark: "…", className: "text-muted-safe" },
  unknown: { mark: "?", className: "text-muted-safe" },
};

export function PreflightPanel({ draft, source, sourceReason }: PreflightPanelProps) {
  const checks: CheckRow[] = [
    draft.resumeId
      ? draft.profile
        ? { id: "cv", state: "ok", text: "CV uploaded and facts extracted." }
        : {
            id: "cv",
            state: "ok",
            text: "CV uploaded; extraction is still running or needs review on the CV step.",
          }
      : { id: "cv", state: "action", text: "Upload your CV on step 1." },
    draft.includedRoles.length > 0
      ? { id: "role", state: "ok", text: "Target role set." }
      : {
          id: "role",
          state: "action",
          text: "Describe the work you want, or add a target role.",
        },
    source === "ready"
      ? { id: "source", state: "ok", text: "A search source is operational." }
      : source === "missing"
        ? {
            id: "source",
            state: "action",
            text: "No search source is operational yet.",
          }
        : source === "checking"
          ? { id: "source", state: "pending", text: "Checking search sources…" }
          : {
              id: "source",
              state: "unknown",
              text: "Source status could not be verified; starting the search will name anything missing.",
            },
  ];

  return (
    <section
      aria-labelledby="preflight-heading"
      className="mb-6 rounded-lg border border-border p-4"
      data-testid="preflight-panel"
    >
      <h2 id="preflight-heading" className="mb-2 text-sm font-semibold">
        Before your first search
      </h2>
      <ul className="flex flex-col gap-1.5 text-sm">
        {checks.map((check) => {
          const marker = STATE_MARKERS[check.state];
          return (
            <li key={check.id} className="flex items-start gap-2">
              <span aria-hidden="true" className={`font-semibold ${marker.className}`}>
                {marker.mark}
              </span>
              <span>
                {check.text}{" "}
                {check.id === "cv" && check.state === "action" ? (
                  <Link to="/onboarding/1" className="font-medium underline">
                    Go to the CV step
                  </Link>
                ) : null}
                {check.id === "source" && check.state === "action" ? (
                  <>
                    <Link to="/connections" className="font-medium underline">
                      Connect a source in Connections
                    </Link>
                    {sourceReason ? (
                      <span className="text-muted-safe"> ({sourceReason})</span>
                    ) : null}
                  </>
                ) : null}
              </span>
            </li>
          );
        })}
      </ul>
      <p className="mt-3 text-xs text-muted-safe">
        Applications are prepared for your review only — nothing is auto-submitted.
        Submission stays off until you raise the submit cap on the preferences page.
      </p>
    </section>
  );
}
