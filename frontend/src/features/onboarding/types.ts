/**
 * Onboarding wizard types.
 *
 * The wizard is a minimal first-value path: two essential steps
 * (CV, then the search definition) and an optional preferences page
 * for everything the old eight-step funnel asked for up front. The
 * eight steps are gone as a funnel; their URLs are not - legacy
 * `/onboarding/3`-`/onboarding/8` deep links redirect to the matching
 * preferences section through `LEGACY_STEP_REDIRECTS` rather than
 * discarding the draft the candidate was mid-way through.
 *
 * Every shape the wizard renders or persists is declared here, or
 * re-exported from where it already lives, so the draft, the API
 * client and the step components share one contract. Field names
 * mirror the backend's Pydantic schemas exactly, so a draft
 * converts to a `PUT /api/settings` payload without translation.
 *
 * The stored preferences are the exception: `SettingsResponse` and
 * `SettingsPayload` are declared once in `lib/api.ts`, because the
 * settings page, the dashboard and the search assistant write the
 * same document, and two declarations of one payload are two
 * contracts that can drift apart. This module imports them from
 * there rather than restating them.
 */

export const WIZARD_STEPS = [1, 2] as const;

export type WizardStep = (typeof WIZARD_STEPS)[number];

/** The last step: the search definition, and the only one that starts a run. */
export const FINAL_STEP: WizardStep = 2;

export const STEP_LABELS: Record<WizardStep, string> = {
  1: "Your CV",
  2: "Your search",
};

/** The steps the retired eight-step funnel numbered. */
export const LEGACY_STEPS = [3, 4, 5, 6, 7, 8] as const;

export type LegacyStep = (typeof LEGACY_STEPS)[number];

export interface LegacyRedirect {
  readonly to: "/onboarding/preferences" | "/onboarding/2";
  /** The preferences section the step became, when it became one. */
  readonly hash?: string;
  readonly section: string;
}

/**
 * The explicit legacy URL map. A bookmark to an old step lands on the
 * section that now owns that step's fields, with the draft untouched -
 * nothing the candidate typed into the old wizard is discarded by the
 * redirect.
 */
export const LEGACY_STEP_REDIRECTS: Record<LegacyStep, LegacyRedirect> = {
  3: {
    to: "/onboarding/preferences",
    hash: "locations",
    section: "Locations & remote type",
  },
  4: { to: "/onboarding/preferences", hash: "salary", section: "Salary expectations" },
  5: { to: "/onboarding/preferences", hash: "limits", section: "Per-cycle limits" },
  6: { to: "/onboarding/preferences", hash: "exclusions", section: "Excluded companies" },
  7: { to: "/onboarding/preferences", hash: "filters", section: "Advanced filters" },
  // The old review step is what step 2 now is: the place a run starts.
  8: { to: "/onboarding/2", section: "Review" },
};

/** How far from the candidate's locations a posting may be. */
export type RemoteScope = "global" | "country" | "region" | "site_only" | "unknown";

export interface RemoteScopeOption {
  readonly value: RemoteScope;
  readonly label: string;
  readonly description: string;
}

export const REMOTE_SCOPES: readonly RemoteScopeOption[] = [
  {
    value: "global",
    label: "Global",
    description: "Anywhere in the world.",
  },
  {
    value: "country",
    label: "Country",
    description: "Within the country of each location.",
  },
  {
    value: "region",
    label: "Region",
    description: "Within the region of each location.",
  },
  {
    value: "site_only",
    label: "On-site only",
    description: "Only at the location itself.",
  },
  {
    value: "unknown",
    label: "Not specified",
    description: "No remote preference yet.",
  },
];

/**
 * The freshness windows step 7 offers.
 *
 * `ANY_AGE_DAYS` is the widest window the persisted preferences can
 * express: `max_age_days` is validated to be at least 1, so there is
 * no "ignore the posting's age" state to store, and writing `0` would
 * be refused. "Any age" is therefore a hundred-year window, and the
 * label says so rather than pretending the backend has a flag.
 */
export const ANY_AGE_DAYS = 36500;

export interface FreshnessOption {
  readonly value: string;
  readonly label: string;
}

export const FRESHNESS_OPTIONS: readonly FreshnessOption[] = [
  { value: "1", label: "Past 24 hours" },
  { value: "3", label: "Past 3 days" },
  { value: "7", label: "Past week" },
  { value: "14", label: "Past 2 weeks" },
  { value: "30", label: "Past 30 days" },
  { value: String(ANY_AGE_DAYS), label: "Any age (stored as a 100-year window)" },
];

/** The employment types an adapter may classify a posting as. */
export const EMPLOYMENT_TYPE_OPTIONS: readonly string[] = [
  "full_time",
  "part_time",
  "contract",
  "freelance",
  "internship",
  "temporary",
  "unknown",
];

/** The seniority levels the ranking layer understands. */
export const SENIORITY_OPTIONS: readonly string[] = [
  "INTERN",
  "ENTRY",
  "JUNIOR",
  "MID",
  "SENIOR",
  "STAFF",
  "PRINCIPAL",
  "LEAD",
  "DIRECTOR",
];

/** How involved a posting may be and still be considered. */
export const COMPLEXITY_OPTIONS: readonly { value: string; label: string }[] = [
  { value: "simple", label: "Simple" },
  { value: "moderate", label: "Moderate" },
  { value: "complex", label: "Complex" },
  { value: "unknown", label: "No preference" },
];

/** How a company name is matched against a posting's employer. */
export const COMPANY_MATCH_MODES: readonly { value: string; label: string }[] = [
  { value: "exact", label: "Exact match" },
  { value: "substring", label: "Contains (default)" },
  { value: "regex", label: "Regular expression" },
];

/** Normalised pay cadence, mirroring the backend's `SalaryPeriod`. */
export type SalaryPeriod = "HOUR" | "DAY" | "WEEK" | "MONTH" | "YEAR";

export interface SalaryPeriodOption {
  readonly value: SalaryPeriod;
  readonly label: string;
}

export const SALARY_PERIODS: readonly SalaryPeriodOption[] = [
  { value: "HOUR", label: "per hour" },
  { value: "DAY", label: "per day" },
  { value: "WEEK", label: "per week" },
  { value: "MONTH", label: "per month" },
  { value: "YEAR", label: "per year" },
];

/** The profile extracted from the CV (`GET /api/profile`). */
export interface CandidateProfile {
  full_name: string;
  email: string;
  phone: string | null;
  location_city: string | null;
  location_country: string | null;
  headline: string | null;
  summary: string | null;
  links: string[];
  original_resume_id: string | null;
  extracted_at: string | null;
}

export interface EvidenceSpan {
  source_id: string;
  source_kind: string;
  start: number;
  end: number;
  excerpt: string;
  section: string | null;
}

/** One verified career fact (`GET /api/profile/facts`). */
export interface CareerFact {
  id: string;
  category: string;
  title: string;
  organization: string | null;
  description: string | null;
  started_on: string | null;
  ended_on: string | null;
  months_duration: number | null;
  origin: string;
  confidence: number;
  allowed_for_application: boolean;
  is_current: boolean;
  evidence: EvidenceSpan[];
}

/** The stored resume (`POST /api/resumes`). */
export interface ResumeUploadResponse {
  id: string;
  filename: string;
  content_type: string;
  content_hash: string;
  size_bytes: number;
  is_scanned: boolean;
  page_count: number | null;
  warnings: string[];
  already_stored: boolean;
}

export interface ResumeSummary {
  id: string;
  label: string;
  kind: string;
  filename: string;
  content_hash: string;
  size_bytes: number;
  is_scanned: boolean;
  page_count: number | null;
  /** Why the last extraction run failed, null when it has not. */
  extraction_error?: string | null;
  extraction_failed_at?: string | null;
}

/** A salary expectation while editing: the amount stays a raw string. */
export interface SalaryExpectation {
  amount: string;
  period: SalaryPeriod;
}

/**
 * The resumable wizard draft. Persisted to `sessionStorage` on every
 * change and restored on load, so a reload mid-wizard loses nothing.
 */
export interface OnboardingDraft {
  resumeId: string | null;
  resumeFilename: string | null;
  profile: CandidateProfile | null;
  includedRoles: string[];
  roleAliases: Record<string, string>;
  locations: string[];
  remoteScope: RemoteScope;
  salaryEgp: SalaryExpectation;
  salaryUsd: SalaryExpectation;
  limits: {
    discover: string;
    shortlist: string;
    prepare: string;
    submit: string;
  };
  excludedCompanies: string[];
  preferredCompanies: string[];
  companyMatchMode: string;
  employmentTypes: string[];
  seniorityLevels: string[];
  /** Days; `ANY_AGE_DAYS` is the widest the preferences can express. */
  maxAgeDays: string;
  easyApplyOnly: boolean;
  complexityCeiling: string;
  requireDisclosedSalary: boolean;
  technologies: string[];
  minExperienceYears: string;
}

export const DEFAULT_DRAFT: OnboardingDraft = {
  resumeId: null,
  resumeFilename: null,
  profile: null,
  includedRoles: [],
  roleAliases: {},
  locations: [],
  remoteScope: "unknown",
  salaryEgp: { amount: "", period: "MONTH" },
  salaryUsd: { amount: "", period: "YEAR" },
  // Submissions default to none: the fast path prepares applications
  // for review and never auto-submits. Raising the submit cap is a
  // deliberate act on the preferences page, never something the wizard
  // picks for the candidate.
  limits: { discover: "50", shortlist: "25", prepare: "10", submit: "0" },
  excludedCompanies: [],
  preferredCompanies: [],
  companyMatchMode: "substring",
  employmentTypes: [],
  seniorityLevels: [],
  maxAgeDays: "14",
  easyApplyOnly: false,
  complexityCeiling: "unknown",
  requireDisclosedSalary: false,
  technologies: [],
  minExperienceYears: "0",
};
