/**
 * The optional Preferences expander on the search-definition step.
 *
 * Country/remote eligibility and salary, in one compact collapsible —
 * reviewed here if the candidate wants to, never required as extra
 * screens before the first search. Skipping it is a real choice with
 * stated consequences (the search runs everywhere and keeps postings
 * that never stated a pay), and the summary line says which choice is
 * in effect so a skipped expander cannot read as an answered one. The
 * full set of constraints — limits, exclusions, filters — lives on the
 * preferences page, linked below.
 */

import { Link } from "@tanstack/react-router";

import { StepLocations } from "../steps/StepLocations";
import { StepSalary } from "../steps/StepSalary";
import type { OnboardingDraft } from "../types";
import type { FieldErrors } from "../validation";

interface PreferencesExpanderProps {
  readonly draft: OnboardingDraft;
  readonly errors: FieldErrors;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
}

/** One line naming the constraint choices currently in effect. */
function constraintSummary(draft: OnboardingDraft): string {
  const where =
    draft.locations.length > 0
      ? draft.locations.join(", ")
      : "anywhere (no locations set)";
  const salary =
    draft.salaryEgp.amount.trim() || draft.salaryUsd.amount.trim()
      ? "salary floor set"
      : "no salary floor";
  return `${where} · ${salary}`;
}

export function PreferencesExpander({
  draft,
  errors,
  onUpdate,
}: PreferencesExpanderProps) {
  return (
    <details
      className="mb-6 rounded-lg border border-border-subtle p-4"
      data-testid="preferences-expander"
    >
      <summary className="cursor-pointer text-sm font-medium">
        Preferences (optional) —{" "}
        <span className="font-normal text-secondary">{constraintSummary(draft)}</span>
      </summary>
      <p className="mt-2 mb-4 text-xs text-muted-safe">
        Both are safe to skip: with no locations the search runs everywhere, and with no
        salary floor it keeps postings that never stated a pay. Limits, exclusions and
        more filters live on the{" "}
        <Link to="/onboarding/preferences" className="underline">
          preferences page
        </Link>
        .
      </p>
      <div className="flex flex-col gap-6">
        <StepLocations draft={draft} errors={errors} onUpdate={onUpdate} />
        <StepSalary draft={draft} errors={errors} onUpdate={onUpdate} />
      </div>
    </details>
  );
}
