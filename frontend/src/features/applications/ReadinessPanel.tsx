/**
 * The readiness checklist (spec §41, §53).
 *
 * The panel is the screen's own account of why Submit is or is
 * not available, derived from the same rules the submit
 * endpoint re-checks. It never claims readiness the backend
 * would refuse: a checklist that can be talked into passing is
 * worse than no checklist, because it moves the failure to the
 * moment of submission.
 *
 * Every check is text - "Met" / "Not met" - because a
 * candidate who cannot distinguish the two by colour cannot act
 * on them.
 */

import { StatusBadge } from "@/components/ui/status-badge";
import { cn } from "@/lib/utils";

import type { ReadinessCheck } from "./types";

export function ReadinessPanel({
  checks,
  ready,
}: {
  checks: ReadinessCheck[];
  ready: boolean;
}) {
  return (
    <section
      aria-label="Application Readiness"
      className="rounded-lg border border-border-subtle p-4"
    >
      <h2 className="text-sm font-semibold">Application Readiness</h2>
      <p className="mt-1 text-sm text-secondary">
        {ready
          ? "Every check passes. The submission will still be verified by the server before anything is sent."
          : "Submission stays closed until every check passes."}
      </p>
      <ul className="mt-3 space-y-3">
        {checks.map((check) => (
          <li key={check.id} className="text-sm">
            <div className="flex items-start justify-between gap-2">
              <span className="font-medium">{check.label}</span>
              <StatusBadge status={check.passed ? "success" : "danger"}>
                {check.passed ? "Met" : "Not met"}
              </StatusBadge>
            </div>
            <p
              className={cn(
                "mt-1",
                check.passed ? "text-secondary" : "text-status-danger",
              )}
            >
              {check.detail}
            </p>
          </li>
        ))}
      </ul>
    </section>
  );
}
