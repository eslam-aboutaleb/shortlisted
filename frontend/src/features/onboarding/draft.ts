/**
 * Wizard draft persistence.
 *
 * The draft lives in `sessionStorage`, so it survives a reload
 * mid-wizard but not a closed tab: onboarding is a one-shot flow,
 * and a stale draft from last week would be worse than a fresh
 * start. Every change is saved; a corrupted or stale-shaped draft
 * is discarded rather than crashing the wizard.
 */

import {
  COMPANY_MATCH_MODES,
  COMPLEXITY_OPTIONS,
  DEFAULT_DRAFT,
  EMPLOYMENT_TYPE_OPTIONS,
  SENIORITY_OPTIONS,
  type OnboardingDraft,
} from "./types";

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

  /**
   * A list of plain strings from untrusted stored JSON, keeping only
   * the non-blank entries: a stored `[""]` is not an exclusion.
   */
  const nonBlankStrings = (value: unknown): string[] =>
    stringArray(value)
      .map((entry) => entry.trim())
      .filter((entry) => entry.length > 0);

  /** A string that is one of `allowed`, or the fallback. */
  const oneOf = (value: unknown, allowed: readonly string[], fallback: string): string =>
    typeof value === "string" && allowed.includes(value) ? value : fallback;

  const remoteScopes = new Set(["global", "country", "region", "site_only", "unknown"]);
  const complexityValues = COMPLEXITY_OPTIONS.map((option) => option.value);
  const companyModes = COMPANY_MATCH_MODES.map((mode) => mode.value);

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
    excludedCompanies: nonBlankStrings(raw.excludedCompanies),
    preferredCompanies: nonBlankStrings(raw.preferredCompanies),
    companyMatchMode: oneOf(raw.companyMatchMode, companyModes, base.companyMatchMode),
    employmentTypes: nonBlankStrings(raw.employmentTypes).filter((entry) =>
      EMPLOYMENT_TYPE_OPTIONS.includes(entry),
    ),
    seniorityLevels: nonBlankStrings(raw.seniorityLevels).filter((entry) =>
      SENIORITY_OPTIONS.includes(entry),
    ),
    maxAgeDays: wholeNumberOr(raw.maxAgeDays, base.maxAgeDays),
    easyApplyOnly:
      typeof raw.easyApplyOnly === "boolean" ? raw.easyApplyOnly : base.easyApplyOnly,
    complexityCeiling: oneOf(
      raw.complexityCeiling,
      complexityValues,
      base.complexityCeiling,
    ),
    requireDisclosedSalary:
      typeof raw.requireDisclosedSalary === "boolean"
        ? raw.requireDisclosedSalary
        : base.requireDisclosedSalary,
    technologies: nonBlankStrings(raw.technologies),
    minExperienceYears: wholeNumberOr(raw.minExperienceYears, base.minExperienceYears),
  };
}

/**
 * A whole number of 0 or more, as a string.
 *
 * The freshness window and the experience floor are stored as strings
 * because the wizard edits them as free text and refuses to send a
 * field mid-keystroke. A stale or tampered value that is not a whole
 * number falls back to the default rather than flowing into the
 * payload, where the backend would refuse it.
 */
function wholeNumberOr(value: unknown, fallback: string): string {
  return typeof value === "string" && /^\d+$/.test(value.trim())
    ? value.trim()
    : fallback;
}
