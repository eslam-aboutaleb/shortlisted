/**
 * Onboarding page — the wizard's route component.
 *
 * Owns the draft: restored from `sessionStorage` on load
 * (so a reload mid-wizard resumes where the candidate
 * left off), saved on every change, and cleared on
 * completion. Completion reads the stored settings,
 * merges the wizard's fields in, and writes them back
 * with optimistic concurrency (`PUT /api/settings`).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useRouterState } from "@tanstack/react-router";

import { ApiProblem, api, type SettingsPayload, type SettingsResponse } from "@/lib/api";

import { onboardingApi } from "./api";
import { hasDraft, clearDraft, loadDraft, saveDraft } from "./draft";
import { parseWholeNumber } from "./seed";
import { PageHeader } from "@/components/layout/AppShell";
import {
  DEFAULT_DRAFT,
  type OnboardingDraft,
  type WizardStep,
  WIZARD_STEPS,
} from "./types";
import { WizardShell } from "./WizardShell";

const DRAFT_RESTORED_NOTICE = "Resumed from where you left off.";

export function OnboardingPage() {
  const pathname = useRouterState({
    select: (state) => state.location.pathname,
  });
  const navigate = useNavigate();
  const step = parseStep(pathname);

  const [draft, setDraft] = useState<OnboardingDraft>(() => loadDraft());
  const [resumed, setResumed] = useState<boolean>(() => hasDraft());
  const [completed, setCompleted] = useState(false);
  const [searchRefusal, setSearchRefusal] = useState<ApiProblem | null>(null);
  /**
   * One idempotency key per wizard run. A double press, or a retry
   * after a network error, joins the same discovery run rather than
   * starting a second one — which is the backend's contract for
   * `POST /api/search`, not a guess.
   */
  const searchKey = useRef(`onboarding:${Date.now().toString(36)}`);

  const update = useCallback((patch: Partial<OnboardingDraft>) => {
    setDraft((current) => ({ ...current, ...patch }));
  }, []);

  // Every change is persisted, so a reload mid-wizard
  // restores the exact state. An untouched draft is not
  // persisted at all, so "Start over" stays over.
  useEffect(() => {
    if (draft === DEFAULT_DRAFT) {
      clearDraft();
    } else {
      saveDraft(draft);
    }
  }, [draft]);

  // An out-of-range or non-numeric step redirects to the
  // first step rather than rendering an empty wizard.
  // The guard on the pathname matters: during navigation
  // away from the wizard, the pathname transiently stops
  // matching a step, and redirecting then would cancel
  // the pending navigation and replace it with step 1.
  useEffect(() => {
    if (step === null && pathname.startsWith("/onboarding")) {
      void navigate({ to: "/onboarding/1", replace: true });
    }
  }, [step, pathname, navigate]);

  /**
   * Finish onboarding: write the preferences, then start the search.
   *
   * The order matters. The preferences are written first so the run
   * that follows is searching with what the candidate just reviewed;
   * a run started against the previous preferences would be a run the
   * candidate did not ask for. If the search itself is then refused,
   * the write has already succeeded and the candidate is told *that*
   * specifically, rather than being told onboarding failed.
   */
  const complete = useCallback(async () => {
    const current = await onboardingApi.getSettings();
    try {
      await onboardingApi.updateSettings(buildSettingsPayload(current, draft));
    } catch (error) {
      // Optimistic concurrency: the stored preferences moved since we
      // read them. Re-read once and retry with the fresh version; a
      // second conflict is a real error the candidate must see.
      if (!(error instanceof ApiProblem) || error.status !== 409) {
        throw error;
      }
      const fresh = await onboardingApi.getSettings();
      await onboardingApi.updateSettings(buildSettingsPayload(fresh, draft));
    }
    try {
      await api.startSearch({ idempotency_key: searchKey.current });
      clearDraft();
      setCompleted(true);
    } catch (error) {
      // The preferences are saved; only the run was refused. Say which,
      // because "onboarding failed" would send the candidate back
      // through eight steps to fix something that is already fixed.
      // A non-problem failure (a network drop, a malformed body) still
      // becomes a refusal to display, so the candidate sees one shape
      // of failure rather than two.
      setSearchRefusal(
        error instanceof ApiProblem
          ? error
          : new ApiProblem({
              type: "about:blank",
              title: "Failed",
              status: 0,
              code: "internal_error",
              detail:
                error instanceof Error && error.message
                  ? `Your preferences were saved, but the search could not start: ${error.message}`
                  : "Your preferences were saved, but the search could not start.",
            }),
      );
    }
  }, [draft]);

  if (step === null) return <></>;

  if (completed) {
    return (
      <div>
        <PageHeader
          title="Onboarding complete"
          description="Your search preferences are saved."
        />
        <p role="status" className="mb-4 text-sm text-secondary">
          The agent can now discover and match jobs against your profile. You can change
          any of this later on the Settings page.
        </p>
        <div className="flex gap-3">
          <Link
            to="/"
            className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover"
          >
            Go to the dashboard
          </Link>
          <Link
            to="/settings"
            className="rounded-md border border-border px-4 py-1.5 text-sm font-medium hover:bg-surface-sunken"
          >
            Review settings
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div>
      <PageHeader
        title="Onboarding"
        description="Eight steps: your CV, your targets, the filters, and a review before anything runs."
      />
      {searchRefusal ? (
        <div
          role="alert"
          className="mb-4 rounded-md border border-status-danger bg-status-danger-surface p-4 text-sm"
        >
          <p className="font-semibold">
            {searchRefusal.isBlocked ? "Blocked by policy" : "The search could not start"}
          </p>
          <p className="mt-1">Your preferences were saved. {searchRefusal.message}</p>
          {searchRefusal.rule ? (
            <p className="mt-1 text-xs text-muted-safe">
              Rule: <code>{searchRefusal.rule}</code>
            </p>
          ) : null}
          <div className="mt-3 flex gap-2">
            <button
              type="button"
              onClick={() => void complete()}
              className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
            >
              Try the search again
            </button>
            <Link
              to="/settings"
              className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
            >
              Review settings
            </Link>
          </div>
        </div>
      ) : null}
      {resumed && step === 1 ? (
        <div
          role="status"
          className="mb-4 rounded-md border border-status-action bg-status-action-surface p-3 text-sm"
        >
          {DRAFT_RESTORED_NOTICE}{" "}
          <button
            type="button"
            onClick={() => {
              clearDraft();
              setDraft(DEFAULT_DRAFT);
              setResumed(false);
            }}
            className="font-medium underline"
          >
            Start over
          </button>
        </div>
      ) : null}
      <WizardShell step={step} draft={draft} onUpdate={update} onComplete={complete} />
    </div>
  );
}

/** Parses `/onboarding/:step` into a valid step, or null. */
function parseStep(pathname: string): WizardStep | null {
  const match = /^\/onboarding\/(\d+)\/?$/.exec(pathname);
  if (!match) return null;
  const value = Number(match[1]);
  // Bounded by the step list rather than a literal, so a ninth step
  // cannot be routed to without also being rendered.
  return WIZARD_STEPS.includes(value as WizardStep) ? (value as WizardStep) : null;
}

/**
 * Merges the wizard's fields into the stored preferences.
 * Everything the wizard does not touch is carried over
 * verbatim, so completing onboarding never resets a
 * setting the candidate made elsewhere.
 */
function buildSettingsPayload(
  current: SettingsResponse,
  draft: OnboardingDraft,
): SettingsPayload {
  const salaryFloors = { ...current.salary_floors };
  const egp = parseWholeNumber(draft.salaryEgp.amount);
  const usd = parseWholeNumber(draft.salaryUsd.amount);
  if (egp !== null) {
    salaryFloors[`EGP/${draft.salaryEgp.period}`] = egp;
  }
  if (usd !== null) {
    salaryFloors[`USD/${draft.salaryUsd.period}`] = usd;
  }
  return {
    ...current,
    included_roles: [...draft.includedRoles],
    role_aliases: { ...draft.roleAliases },
    locations: [...draft.locations],
    remote_scope: draft.remoteScope,
    salary_floors: salaryFloors,
    // The stored multiplier is carried over: the wizard edits the four
    // budgets and has no field for the discovery overfetch factor, so
    // writing the budgets alone would reset a candidate's saved
    // multiplier to the default without saying so.
    limits: {
      ...current.limits,
      discover: Number(draft.limits.discover),
      shortlist: Number(draft.limits.shortlist),
      prepare: Number(draft.limits.prepare),
      submit: Number(draft.limits.submit),
    },
    employment_types: [...draft.employmentTypes],
    seniority_levels: [...draft.seniorityLevels],
    excluded_companies: {
      ...current.excluded_companies,
      names: [...draft.excludedCompanies],
      mode: draft.companyMatchMode,
    },
    preferred_companies: {
      ...current.preferred_companies,
      names: [...draft.preferredCompanies],
      mode: draft.companyMatchMode,
    },
    max_age_days: Number(draft.maxAgeDays),
    complexity_ceiling: draft.complexityCeiling,
    technologies: [...draft.technologies],
    min_experience_years: Number(draft.minExperienceYears),
    require_disclosed_salary: draft.requireDisclosedSalary,
    version: current.version,
  };
}
