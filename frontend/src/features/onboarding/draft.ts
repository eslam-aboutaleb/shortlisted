/**
 * Wizard draft persistence (sub-plan 2.6.1).
 *
 * The draft lives in `sessionStorage`, so it survives a reload
 * mid-wizard but not a closed tab: onboarding is a one-shot flow,
 * and a stale draft from last week would be worse than a fresh
 * start. Every change is saved; a corrupted or stale-shaped draft
 * is discarded rather than crashing the wizard.
 */

import { DEFAULT_DRAFT, type OnboardingDraft } from "./types";

const DRAFT_KEY = "job-agent.onboarding.draft.v1";

/** The valid pay cadences, mirroring the backend's `SalaryPeriod`. */
const SALARY_PERIODS: ReadonlySet<string> = new Set([
  "HOUR",
  "DAY",
  "WEEK",
  "MONTH",
  "YEAR",
]);

export function hasDraft(): boolean {
  try {
    return window.sessionStorage.getItem(DRAFT_KEY) !== null;
  } catch {
    return false;
  }
}

export function loadDraft(): OnboardingDraft {
  try {
    const raw = window.sessionStorage.getItem(DRAFT_KEY);
    if (!raw) return DEFAULT_DRAFT;
    return sanitizeDraft(JSON.parse(raw) as Partial<OnboardingDraft>);
  } catch {
    return DEFAULT_DRAFT;
  }
}

export function saveDraft(draft: OnboardingDraft): void {
  try {
    window.sessionStorage.setItem(DRAFT_KEY, JSON.stringify(draft));
  } catch {
    // sessionStorage can be unavailable (private-mode quota). The
    // wizard still works; it just cannot resume across a reload.
  }
}

export function clearDraft(): void {
  try {
    window.sessionStorage.removeItem(DRAFT_KEY);
  } catch {
    // See saveDraft: persistence is best-effort.
  }
}

/**
 * Rebuilds a draft from untrusted stored JSON. Unknown shapes fall
 * back to the default for that field, so a draft written by an
 * older version never breaks the wizard.
 */
function sanitizeDraft(raw: Partial<OnboardingDraft>): OnboardingDraft {
  const base = DEFAULT_DRAFT;
  const stringArray = (value: unknown): string[] =>
    Array.isArray(value) && value.every((item) => typeof item === "string") ? value : [];

  const stringRecord = (value: unknown): Record<string, string> =>
    typeof value === "object" && value !== null
      ? Object.fromEntries(
          Object.entries(value as Record<string, unknown>).filter(
            (entry): entry is [string, string] => typeof entry[1] === "string",
          ),
        )
      : {};

  /**
   * Rebuilds one salary expectation from untrusted
   * stored JSON. Both fields are validated: an
   * unknown period (from a stale or tampered draft)
   * falls back to the field's own default rather
   * than flowing into a `salary_floors` key the
   * backend would persist.
   */
  const salary = (
    value: unknown,
    fallback: OnboardingDraft["salaryEgp"],
  ): OnboardingDraft["salaryEgp"] => {
    if (typeof value !== "object" || value === null) {
      return fallback;
    }
    const candidate = value as Partial<OnboardingDraft["salaryEgp"]>;
    const amount = typeof candidate.amount === "string" ? candidate.amount : "";
    const period =
      typeof candidate.period === "string" && SALARY_PERIODS.has(candidate.period)
        ? candidate.period
        : fallback.period;
    return { amount, period };
  };

  const limits = (value: unknown): OnboardingDraft["limits"] => {
    const fallback = base.limits;
    if (typeof value !== "object" || value === null) return fallback;
    const candidate = value as Partial<OnboardingDraft["limits"]>;
    return {
      discover:
        typeof candidate.discover === "string" ? candidate.discover : fallback.discover,
      shortlist:
        typeof candidate.shortlist === "string"
          ? candidate.shortlist
          : fallback.shortlist,
      prepare:
        typeof candidate.prepare === "string" ? candidate.prepare : fallback.prepare,
      submit: typeof candidate.submit === "string" ? candidate.submit : fallback.submit,
    };
  };

  const remoteScopes = new Set(["global", "country", "region", "site_only", "unknown"]);

  return {
    resumeId: typeof raw.resumeId === "string" ? raw.resumeId : null,
    resumeFilename: typeof raw.resumeFilename === "string" ? raw.resumeFilename : null,
    profile: typeof raw.profile === "object" && raw.profile !== null ? raw.profile : null,
    includedRoles: stringArray(raw.includedRoles),
    roleAliases: stringRecord(raw.roleAliases),
    locations: stringArray(raw.locations),
    remoteScope:
      typeof raw.remoteScope === "string" && remoteScopes.has(raw.remoteScope)
        ? raw.remoteScope
        : base.remoteScope,
    salaryEgp: salary(raw.salaryEgp, base.salaryEgp),
    salaryUsd: salary(raw.salaryUsd, base.salaryUsd),
    limits: limits(raw.limits),
  };
}
