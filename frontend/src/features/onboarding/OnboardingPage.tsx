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

import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useRouterState } from "@tanstack/react-router";

import { ApiProblem } from "@/lib/api";

import { onboardingApi } from "./api";
import { hasDraft, clearDraft, loadDraft, saveDraft } from "./draft";
import { parseWholeNumber } from "./seed";
import { PageHeader } from "@/components/layout/AppShell";
import {
  DEFAULT_DRAFT,
  type OnboardingDraft,
  type SettingsPayload,
  type SettingsResponse,
  type WizardStep,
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

  const complete = useCallback(async () => {
    const current = await onboardingApi.getSettings();
    const payload = buildSettingsPayload(current, draft);
    try {
      await onboardingApi.updateSettings(payload);
    } catch (error) {
      // Optimistic concurrency: the stored preferences
      // moved since we read them. Re-read once and retry
      // with the fresh version; a second conflict is a
      // real error the candidate must see.
      if (!(error instanceof ApiProblem) || error.status !== 409) {
        throw error;
      }
      const fresh = await onboardingApi.getSettings();
      await onboardingApi.updateSettings(buildSettingsPayload(fresh, draft));
    }
    clearDraft();
    setCompleted(true);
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
            className="rounded-md bg-accent-default px-4 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover"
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
        description="Five steps: your CV, your targets, and the limits the agent works within."
      />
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
  return value >= 1 && value <= 5 ? (value as WizardStep) : null;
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
    limits: {
      discover: Number(draft.limits.discover),
      shortlist: Number(draft.limits.shortlist),
      prepare: Number(draft.limits.prepare),
      submit: Number(draft.limits.submit),
    },
    version: current.version,
  };
}
