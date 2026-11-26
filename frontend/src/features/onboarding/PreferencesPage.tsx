/**
 * Onboarding preferences — every constraint the fast path does not ask for.
 *
 * One scrollable page of the sections the retired eight-step funnel
 * asked for up front: locations, salary, per-cycle limits, exclusions
 * and filters. Each section is the same component the old wizard used,
 * editing the same resumable draft, so a legacy draft's answers are
 * shown and kept here rather than discarded. Nothing on this page is
 * required before the first search; it is written to the stored
 * preferences when the search starts, and stays editable afterwards in
 * Settings.
 *
 * Legacy `/onboarding/3`-`/onboarding/7` deep links redirect here with a
 * section hash (`#locations`, `#salary`, `#limits`, `#exclusions`,
 * `#filters`); the page scrolls the named section into view on arrival.
 */

import { useEffect, useState } from "react";
import { Link, useRouterState } from "@tanstack/react-router";

import { PageHeader } from "@/components/layout/AppShell";

import { clearDraft, loadDraft, saveDraft } from "./draft";
import { StepLocations } from "./steps/StepLocations";
import { StepSalary } from "./steps/StepSalary";
import { StepMaxApplications } from "./steps/StepMaxApplications";
import { StepExcludedCompanies } from "./steps/StepExcludedCompanies";
import { StepAdvancedFilters } from "./steps/StepAdvancedFilters";
import { validateAll } from "./validation";
import { DEFAULT_DRAFT, type OnboardingDraft } from "./types";

export function OnboardingPreferencesPage() {
  const hash = useRouterState({ select: (state) => state.location.hash });
  const [draft, setDraft] = useState<OnboardingDraft>(() => loadDraft());

  // Same contract as the wizard itself: every change is persisted, so a
  // reload or a legacy deep link never loses an edit. An untouched draft
  // is not persisted at all, so "Start over" stays over.
  useEffect(() => {
    if (draft === DEFAULT_DRAFT) {
      clearDraft();
    } else {
      saveDraft(draft);
    }
  }, [draft]);

  // A legacy deep link names its section; land on it rather than at the
  // top of the page.
  useEffect(() => {
    if (!hash) return;
    // Optional-call: jsdom has no scrollIntoView, and a missing section
    // (a stale hash) is a no-op rather than an error boundary.
    document.getElementById(hash)?.scrollIntoView?.();
  }, [hash]);

  const update = (patch: Partial<OnboardingDraft>) => {
    setDraft((current) => ({ ...current, ...patch }));
  };

  // Errors are shown live, per section, from the same validation the
  // start action runs — a value this page would not let the candidate
  // start with is flagged where it is typed, not at the end.
  const errors = validateAll(draft);

  return (
    <div>
      <PageHeader
        title="Search preferences"
        description="Optional constraints for your search. None of this is required before starting; it is saved with your onboarding draft and stays editable in Settings afterwards."
      />
      <p className="mb-6 rounded-md border border-border-subtle bg-surface-sunken p-3 text-sm text-secondary">
        These preferences are written when you start your search from the{" "}
        <Link to="/onboarding/2" className="font-medium underline">
          search step
        </Link>
        . After onboarding they stay editable any time on the{" "}
        <Link to="/settings" className="font-medium underline">
          Settings page
        </Link>
        . Submission is off by default — applications are prepared for review only, until
        you raise the submit cap below.
      </p>
      <div className="flex flex-col gap-10">
        <div id="locations" className="scroll-mt-6">
          <StepLocations draft={draft} errors={errors} onUpdate={update} />
        </div>
        <div id="salary" className="scroll-mt-6">
          <StepSalary draft={draft} errors={errors} onUpdate={update} />
        </div>
        <div id="limits" className="scroll-mt-6">
          <StepMaxApplications draft={draft} errors={errors} onUpdate={update} />
        </div>
        <div id="exclusions" className="scroll-mt-6">
          <StepExcludedCompanies draft={draft} errors={errors} onUpdate={update} />
        </div>
        <div id="filters" className="scroll-mt-6">
          <StepAdvancedFilters draft={draft} errors={errors} onUpdate={update} />
        </div>
      </div>
      <div className="mt-8 border-t border-border-subtle pt-4">
        <Link
          to="/onboarding/2"
          className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover"
        >
          Back to your search
        </Link>
      </div>
    </div>
  );
}
