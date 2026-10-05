/**
 * Onboarding wizard types (spec §38 steps 1–8, sub-plan 2.6).
 *
 * Every shape the wizard renders or persists is declared here so the
 * draft, the API client and the step components share one contract.
 * Field names mirror the backend's Pydantic schemas exactly, so a
 * draft converts to a `PUT /api/settings` payload without translation.
 */

export const WIZARD_STEPS = [1, 2, 3, 4, 5, 6, 7, 8] as const;

export type WizardStep = (typeof WIZARD_STEPS)[number];

/** The last step: the review, and the only one that starts a run. */
export const FINAL_STEP: WizardStep = 8;

export const STEP_LABELS: Record<WizardStep, string> = {
  1: "CV upload",
  2: "Target roles",
  3: "Locations & remote type",
  4: "Salary expectations",
  5: "Max applications",
  6: "Excluded companies",
  7: "Advanced filters",
  8: "Review",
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
}

export interface CompanyFilter {
  names: string[];
  mode: string;
}

export interface SearchLimits {
  discover: number;
  shortlist: number;
  prepare: number;
  submit: number;
}

/** `GET/PUT /api/settings` response and payload base. */
export interface SettingsResponse {
  version: number;
  included_roles: string[];
  excluded_roles: string[];
  role_aliases: Record<string, string>;
  locations: string[];
  remote_scope: RemoteScope;
  employment_types: string[];
  seniority_levels: string[];
  min_experience_years: number;
  salary_floors: Record<string, number>;
  require_disclosed_salary: boolean;
  excluded_companies: CompanyFilter;
  preferred_companies: CompanyFilter;
  max_age_days: number;
  complexity_ceiling: string;
  technologies: string[];
  languages: string[];
  industries: string[];
  limits: SearchLimits;
}

export type SettingsPayload = Omit<SettingsResponse, "version"> & {
  version: number;
};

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
  limits: { discover: "50", shortlist: "25", prepare: "10", submit: "5" },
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
