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

import type { DashboardSummary, JobSummary } from "@/lib/api";

import { salaryRange } from "./state";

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
  /** Applied to the page the candidate is already looking at. */
  readonly remoteType: string;
  /** A floor in the posting's own currency; postings with no stated salary are kept. */
  readonly salaryFloor: string;
}

export const EMPTY_JOB_FILTERS: JobFilters = {
  status: "",
  source: "",
  search: "",
  remoteType: "",
  salaryFloor: "",
};

/** `JobFilters` -> the query string the API understands. */
export function jobQueryParams(filters: JobFilters): Record<string, string> {
  const params: Record<string, string> = {};
  if (filters.status) params.status = filters.status;
  if (filters.source) params.source = filters.source;
  if (filters.search.trim()) params.search = filters.search.trim();
  return params;
}

/**
 * Whether a posting survives the filters the list endpoint does not
 * support.
 *
 * A posting with no stated salary survives a salary floor: it did
 * not state a salary, which is not the same as stating zero, and
 * hiding it would silently drop the postings least likely to be
 * quantified on the vendor's site.
 */
export function passesLocalFilters(job: JobSummary, filters: JobFilters): boolean {
  if (filters.remoteType && job.remote_type !== filters.remoteType) return false;
  const floor = filters.salaryFloor.trim();
  if (!floor) return true;
  const parsed = Number(floor);
  if (!Number.isFinite(parsed)) return true;
  const range = salaryRange(job.salary);
  // A posting that stated no salary survives the floor, and so does a
  // range with no upper end to compare against: neither is a posting
  // that pays less than the floor.
  if (range === null) return true;
  const top = range.max ?? range.min;
  if (top === null) return true;
  const amount = Number(top.amount);
  return !Number.isFinite(amount) || amount >= parsed;
}

/**
 * Whether any *local* filter is narrowing the page.
 *
 * Local means the two filters the endpoint has no parameter for, so
 * they are applied to the pages the browser already holds.
 */
export function hasLocalFilters(filters: JobFilters): boolean {
  return filters.remoteType.length > 0 || filters.salaryFloor.trim().length > 0;
}

/**
 * Whether **any** filter is narrowing the list, server-side or local.
 *
 * The two predicates answer different questions and are deliberately
 * kept apart. `hasLocalFilters` asks *"could the API have done this
 * itself?"* — the question behind the note explaining why the page
 * holds fewer postings than the list returned. `hasAnyFilter` asks
 * *"is anything visibly applied?"* — the question behind a "clear
 * filters" control, which must clear what the candidate can see is
 * applied, including the status, source and search terms that
 * travelled as query parameters. Widening `hasLocalFilters` would make
 * that note speak about server-side narrowing it was never written to
 * explain.
 */
export function hasAnyFilter(filters: JobFilters): boolean {
  return (
    filters.status.length > 0 ||
    filters.source.length > 0 ||
    filters.search.trim().length > 0 ||
    hasLocalFilters(filters)
  );
}
