/**
 * Job and application view models (spec §40, §74).
 *
 * The API's own contracts are re-exported rather than restated:
 * `lib/api.ts` is the single declaration of what the backend sends,
 * and a second, drifted copy of a shape here would be a shape the
 * compiler accepts and the server rejects. What this module adds is
 * the vocabulary the *screen* speaks — the coarse phases of spec §74
 * and the label/tone/action table behind them.
 */

export type {
  FunnelAnalytics,
  FunnelDimensionGroups,
  FunnelGroupCount,
  FunnelStage,
  JobDetail,
  JobListResponse,
  JobSalary,
  JobSummary,
  RecommendedJob,
  ShortlistResponse,
} from "@/lib/api";

import type { DashboardSummary } from "@/lib/api";

/** The five dashboard cards (spec §39), in the order the summary declares them. */
export const DASHBOARD_CARDS = [
  {
    key: "new_matches",
    label: "New matches",
    description: "Discovered and scored, not yet shortlisted.",
  },
  {
    key: "shortlisted",
    label: "Shortlisted",
    description: "On your shortlist, waiting for you to decide.",
  },
  {
    key: "ready_to_apply",
    label: "Ready to apply",
    description: "Prepared and waiting for your review.",
  },
  {
    key: "applied",
    label: "Applied",
    description: "Submitted, with a confirmation the run verified.",
  },
  {
    key: "needs_your_input",
    label: "Needs your input",
    description: "A person is waiting. Only you can clear these.",
  },
] as const;

export type DashboardCardKey = (typeof DASHBOARD_CARDS)[number]["key"];

/** One dashboard card: its number, and the statuses that number counts. */
export interface DashboardCardView {
  readonly key: DashboardCardKey;
  readonly label: string;
  readonly description: string;
  readonly value: number;
  /**
   * The statuses behind the number, verbatim from
   * `card_statuses`. Empty when the summary published none, which is
   * shown as "not stated" rather than as an empty claim.
   */
  readonly statuses: readonly string[];
}

/** The five cards, each carrying what its number counts. */
export function dashboardCards(summary: DashboardSummary): DashboardCardView[] {
  return DASHBOARD_CARDS.map((card) => ({
    key: card.key,
    label: card.label,
    description: card.description,
    value: summary[card.key],
    statuses: summary.card_statuses?.[card.key] ?? [],
  }));
}

/** The query parameters the jobs list endpoint accepts (spec §40). */
export interface JobFilters {
  readonly status: string;
  readonly source: string;
  readonly search: string;
  readonly remoteType: string;
  readonly salaryFloor: string;
  readonly salaryCurrency?: string;
  readonly salaryPeriod?: string;
  readonly salaryUnknown?: string;
  readonly eligibilityCountry?: string;
  readonly eligibilityPolicy?: string;
}

export const EMPTY_JOB_FILTERS: JobFilters = {
  status: "",
  source: "",
  search: "",
  remoteType: "",
  salaryFloor: "",
  salaryCurrency: "USD",
  salaryPeriod: "MONTH",
  salaryUnknown: "INCLUDE_WITH_LABEL",
};

export function validSalaryFilter(filters: JobFilters): boolean {
  return (
    filters.salaryFloor === "" ||
    (/^\d+(\.\d+)?$/.test(filters.salaryFloor) &&
      Number.isFinite(Number(filters.salaryFloor)) &&
      Number(filters.salaryFloor) <= 1e12)
  );
}

export function validResidenceFilter(filters: JobFilters): boolean {
  return !filters.eligibilityCountry || /^[A-Z]{2}$/.test(filters.eligibilityCountry);
}

/** All displayed filters are server predicates; original decimal text is preserved. */
export function jobQueryParams(filters: JobFilters): Record<string, string> {
  const params: Record<string, string> = {};
  if (filters.status) params.status = filters.status;
  if (filters.source) params.source = filters.source;
  if (filters.search.trim()) params.search = filters.search.trim();
  if (filters.remoteType) params.remote_type = filters.remoteType;
  if (filters.eligibilityCountry) {
    params.eligibility_country = filters.eligibilityCountry;
    params.eligibility_policy = filters.eligibilityPolicy ?? "ALLOW_UNKNOWN_FOR_REVIEW";
  }
  if (filters.salaryFloor) {
    params.salary_amount = filters.salaryFloor;
    params.salary_currency = filters.salaryCurrency ?? "USD";
    params.salary_period = filters.salaryPeriod ?? "MONTH";
    params.salary_unknown = filters.salaryUnknown ?? "INCLUDE_WITH_LABEL";
  }
  return params;
}

/** Whether any server-backed predicate is selected. */
export function hasAnyFilter(filters: JobFilters): boolean {
  return (
    filters.status.length > 0 ||
    filters.source.length > 0 ||
    filters.search.trim().length > 0 ||
    filters.remoteType.length > 0 ||
    filters.salaryFloor.trim().length > 0 ||
    Boolean(filters.eligibilityCountry)
  );
}
