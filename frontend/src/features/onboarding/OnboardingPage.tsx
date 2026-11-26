/**
 * Onboarding page — the minimal first-value path.
 *
 * Two essential steps instead of the retired eight-step funnel:
 *
 *  1. Upload or choose a CV and confirm the extracted facts.
 *  2. Describe the desired work, review the honest preflight, and start
 *     the search. Locations and salary sit in a single optional
 *     Preferences expander; everything else lives on
 *     `/onboarding/preferences`.
 *
 * The page owns the draft: restored from `sessionStorage` on load (so a
 * reload mid-wizard resumes where the candidate left off), saved on
 * every change, and cleared on completion. Legacy `/onboarding/3`-`/onboarding/8`
 * deep links redirect through `LEGACY_STEP_REDIRECTS` with the draft
 * untouched. Completion reads the stored settings, merges the draft's
 * fields in, and writes them back with optimistic concurrency
 * (`PUT /api/settings`), then starts the search; the backend's own
 * refusal — not a client guess — is what reports a missing source.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useRouterState } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";

import { ApiProblem, api, type SettingsPayload, type SettingsResponse } from "@/lib/api";

import { onboardingApi } from "./api";
import { hasDraft, clearDraft, loadDraft, saveDraft } from "./draft";
import { parseWholeNumber } from "./seed";
import { PageHeader } from "@/components/layout/AppShell";
import { ErrorSummary } from "./components/Field";
import { PreflightPanel, type SourceStatus } from "./components/PreflightPanel";
import { PreferencesExpander } from "./components/PreferencesExpander";
import { StepCvUpload } from "./steps/StepCvUpload";
import { StepDescribeRole } from "./steps/StepDescribeRole";
import { validateAll, validateStep, type FieldErrors } from "./validation";
import {
  DEFAULT_DRAFT,
  LEGACY_STEP_REDIRECTS,
  STEP_LABELS,
  WIZARD_STEPS,
  type LegacyStep,
  type OnboardingDraft,
  type WizardStep,
} from "./types";

const DRAFT_RESTORED_NOTICE = "Resumed from where you left off.";

export function OnboardingPage() {
  const pathname = useRouterState({
    select: (state) => state.location.pathname,
  });
  const navigate = useNavigate();
  const step = parseStep(pathname);
  const legacyStep = parseLegacyStep(pathname);

  const [draft, setDraft] = useState<OnboardingDraft>(() => loadDraft());
  const [resumed, setResumed] = useState<boolean>(() => hasDraft());
  const [completed, setCompleted] = useState(false);
  const [searchRefusal, setSearchRefusal] = useState<ApiProblem | null>(null);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [starting, setStarting] = useState(false);
  const [completionError, setCompletionError] = useState<string | null>(null);
  const formRef = useRef<HTMLDivElement>(null);
  /**
   * One idempotency key per wizard run. A double press, or a retry
   * after a network error, joins the same discovery run rather than
   * starting a second one — which is the backend's contract for
   * `POST /api/search`, not a guess.
   */
  const searchKey = useRef(`onboarding:${Date.now().toString(36)}`);

  /**
   * The preflight's source check: the deployment's declared search
   * providers. A read that failed is `unknown`, never "missing" — the
   * search itself is the final word on whether a source is operational.
   */
  const providers = useQuery({
    queryKey: ["onboarding-search-providers"],
    queryFn: () => api.listSearchProviders(),
    staleTime: 30_000,
    retry: false,
  });
  const sourceStatus: SourceStatus = providers.data
    ? providers.data.some((provider) => provider.authorized)
      ? "ready"
      : "missing"
    : providers.isError
      ? "unknown"
      : "checking";
  const sourceReason =
    sourceStatus === "missing"
      ? (providers.data?.find((provider) => provider.reason)?.reason ?? null)
      : null;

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

  // A step change is a fresh form: stale errors from the previous step
  // must not survive into it.
  useEffect(() => {
    setErrors({});
    setCompletionError(null);
  }, [step]);

  // Focus management: on a failed submit, move focus to
  // the first invalid control so a keyboard or screen
  // reader user lands on the problem, not the button.
  useEffect(() => {
    if (Object.keys(errors).length === 0) return;
    const firstInvalid = formRef.current?.querySelector<HTMLElement>(
      "[aria-invalid='true']",
    );
    firstInvalid?.focus();
  }, [errors]);

  /**
   * Legacy deep links redirect to the section that now owns their
   * fields, draft untouched. An out-of-range or non-numeric step
   * redirects to the first step rather than rendering an empty wizard.
   * The guard on the pathname matters: during navigation away from the
   * wizard, the pathname transiently stops matching a step, and
   * redirecting then would cancel the pending navigation.
   */
  useEffect(() => {
    if (legacyStep !== null) {
      const target = LEGACY_STEP_REDIRECTS[legacyStep];
      if (target.to === "/onboarding/preferences") {
        void navigate({
          to: "/onboarding/preferences",
          hash: target.hash ?? "",
          replace: true,
        });
      } else {
        void navigate({ to: target.to, replace: true });
      }
      return;
    }
    // Only a direct step path is the wizard's to correct. During
    // navigation to `/onboarding/preferences` the old route stays
    // mounted while the new one loads, and redirecting then would
    // cancel the pending navigation and replace it with step 1.
    if (
      step === null &&
      pathname.startsWith("/onboarding") &&
      !pathname.startsWith("/onboarding/preferences")
    ) {
      void navigate({ to: "/onboarding/1", replace: true });
    }
  }, [legacyStep, step, pathname, navigate]);

  const handleContinue = useCallback(() => {
    if (step === null) return;
    const stepErrors = validateStep(step, draft);
    setErrors(stepErrors);
    if (Object.keys(stepErrors).length > 0) return;
    if (step < WIZARD_STEPS.length) {
      void navigate({ to: `/onboarding/${step + 1}` });
    }
  }, [step, draft, navigate]);

  /**
   * Finish onboarding: write the preferences, then start the search.
   *
   * The order matters. The preferences are written first so the run
   * that follows is searching with what the candidate just reviewed;
   * a run started against the previous preferences would be a run the
   * candidate did not ask for. If the search itself is then refused,
   * the write has already succeeded and the candidate is told *that*
   * specifically, rather than being told onboarding failed.
   *
   * Everything the draft holds is validated before the write — the fast
   * path asks for only CV and roles, but the write persists the whole
   * draft, so a value the preferences page would refuse must not reach
   * the stored settings either.
   */
  const complete = useCallback(async () => {
    const allErrors = validateAll(draft);
    setErrors(allErrors);
    if (Object.keys(allErrors).length > 0) return;
    setStarting(true);
    setCompletionError(null);
    try {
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
        // through the wizard to fix something that is already fixed.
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
    } catch (error) {
      setCompletionError(
        error instanceof Error ? error.message : "Your preferences could not be saved.",
      );
    } finally {
      setStarting(false);
    }
  }, [draft]);

  if (step === null) return <></>;

  if (completed) {
    return (
      <div>
        <PageHeader
          title="Onboarding complete"
          description="Your search preferences are saved and your first search is running."
        />
        <p role="status" className="mb-4 text-sm text-secondary">
          The agent is discovering jobs against your profile. Applications are prepared
          for your review only — nothing is auto-submitted. Results appear on the
          dashboard as the run stores them.
        </p>
        <SearchConstraintsSummary draft={draft} />
        <div className="mt-6 flex gap-3">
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
        description="Two steps to your first search: your CV, then the work you want. Everything else is optional and waits on the preferences page."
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
          <div className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => void complete()}
              className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
            >
              Try the search again
            </button>
            <Link
              to="/connections"
              className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
            >
              Connect a source
            </Link>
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

      <StepIndicator step={step} />

      <div ref={formRef}>
        <ErrorSummary
          errors={errors}
          onFixResume={
            step === 1 ? undefined : () => void navigate({ to: "/onboarding/1" })
          }
        />

        {completionError ? (
          <div
            role="alert"
            className="mb-4 rounded-md border border-status-danger bg-status-danger-surface p-4 text-sm"
          >
            {completionError}
          </div>
        ) : null}

        {step === 1 ? (
          <StepCvUpload draft={draft} errors={errors} onUpdate={update} />
        ) : null}
        {step === 2 ? (
          <>
            <StepDescribeRole draft={draft} errors={errors} onUpdate={update} />
            <PreferencesExpander draft={draft} errors={errors} onUpdate={update} />
            <PreflightPanel
              draft={draft}
              source={sourceStatus}
              sourceReason={sourceReason}
            />
          </>
        ) : null}
      </div>

      <div className="mt-6 flex items-center justify-between border-t border-border-subtle pt-4">
        {step > 1 ? (
          <Link
            to={`/onboarding/${step - 1}`}
            className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
          >
            Back
          </Link>
        ) : (
          <Link
            to="/"
            className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
          >
            Cancel
          </Link>
        )}
        {step === 1 ? (
          <button
            type="button"
            onClick={handleContinue}
            className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
          >
            Continue
          </button>
        ) : (
          /*
           * The last step carries its own primary action — "Start job
           * search" — because starting a search is not the same act as
           * finishing the form.
           */
          <button
            type="button"
            onClick={() => void complete()}
            disabled={starting}
            className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
          >
            {starting ? "Starting…" : "Start job search"}
          </button>
        )}
      </div>
    </div>
  );
}

/**
 * The two-step indicator. Deliberately not the retired eight-step
 * breadcrumb: the funnel is two steps, and the indicator says so on
 * every viewport.
 */
function StepIndicator({ step }: { readonly step: WizardStep }) {
  return (
    <nav aria-label="Onboarding progress" className="mb-6">
      <ol className="flex flex-wrap gap-2">
        {WIZARD_STEPS.map((candidate) => {
          const current = candidate === step;
          const done = candidate < step;
          return (
            <li key={candidate} aria-current={current ? "step" : undefined}>
              <Link
                to={`/onboarding/${candidate}`}
                className={[
                  "flex items-center gap-2 rounded-md px-3 py-1.5 text-sm",
                  current
                    ? "bg-accent-subtle font-semibold"
                    : "text-secondary hover:bg-surface-sunken",
                ].join(" ")}
              >
                <span
                  aria-hidden="true"
                  className={[
                    "flex h-5 w-5 items-center justify-center rounded-full border text-xs",
                    done || current ? "border-accent text-accent" : "border-border",
                  ].join(" ")}
                >
                  {done ? "✓" : candidate}
                </span>
                {STEP_LABELS[candidate]}
              </Link>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

/**
 * The constraints the run just started with, named once at the results
 * stage with one-click edit links — the optional review the fast path
 * owes the candidate after skipping the constraint screens. Shown once,
 * on completion; it does not follow the candidate around afterwards.
 */
function SearchConstraintsSummary({ draft }: { readonly draft: OnboardingDraft }) {
  const remote =
    draft.remoteScope === "unknown" ? "no remote preference" : draft.remoteScope;
  const constraints: { label: string; value: string; hash: string }[] = [
    {
      label: "Locations",
      value:
        draft.locations.length > 0
          ? `${draft.locations.join(", ")} (${remote})`
          : `Anywhere (${remote})`,
      hash: "locations",
    },
    {
      label: "Salary floor",
      value:
        draft.salaryEgp.amount.trim() || draft.salaryUsd.amount.trim()
          ? "Set"
          : "None — postings that never stated a pay are kept",
      hash: "salary",
    },
    {
      label: "Excluded companies",
      value:
        draft.excludedCompanies.length > 0 ? draft.excludedCompanies.join(", ") : "None",
      hash: "exclusions",
    },
    {
      label: "Submissions",
      value:
        Number(draft.limits.submit) > 0
          ? `Up to ${draft.limits.submit} per cycle after review`
          : "Off — applications are prepared for review only",
      hash: "limits",
    },
  ];
  return (
    <section
      aria-labelledby="constraints-heading"
      className="rounded-lg border border-border p-4"
    >
      <h2 id="constraints-heading" className="mb-2 text-sm font-semibold">
        Review search constraints
      </h2>
      <dl className="flex flex-col gap-2 text-sm">
        {constraints.map((constraint) => (
          <div key={constraint.label} className="flex flex-wrap items-baseline gap-x-2">
            <dt className="font-medium">{constraint.label}:</dt>
            <dd className="text-secondary">{constraint.value}</dd>
            <dd>
              <Link
                to="/onboarding/preferences"
                hash={constraint.hash}
                className="text-xs font-medium underline"
              >
                Edit
              </Link>
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** Parses `/onboarding/:step` into a valid step, or null. */
function parseStep(pathname: string): WizardStep | null {
  const match = /^\/onboarding\/(\d+)\/?$/.exec(pathname);
  if (!match) return null;
  const value = Number(match[1]);
  // Bounded by the step list rather than a literal, so a retired step
  // cannot render as the wizard by accident.
  return WIZARD_STEPS.includes(value as WizardStep) ? (value as WizardStep) : null;
}

/** Parses `/onboarding/:step` into a retired eight-funnel step, or null. */
function parseLegacyStep(pathname: string): LegacyStep | null {
  const match = /^\/onboarding\/(\d+)\/?$/.exec(pathname);
  if (!match) return null;
  const value = Number(match[1]);
  return value >= 3 && value <= 8 ? (value as LegacyStep) : null;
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
