/**
 * The job and application state model (spec §74).
 *
 * Two closed vocabularies meet here. The API persists a fine-grained
 * lifecycle (`JobStatus`, `ApplicationStatus`); a candidate reads a
 * handful of phases. This module owns the mapping and the label,
 * tone and action table behind it, in one place, so a badge can never
 * mean two different things on two screens.
 *
 * Two decisions shape the whole module.
 *
 * **A guess is not a mapping.** Every persisted status has a phase,
 * but not every status is one this model knows. `jobPhase` returns
 * `null` for a status it has never heard of and the screen then
 * renders that status' own name, because silently rendering an
 * unknown status as "New" is a claim about the posting that nobody
 * made. The same rule applies to the application outcomes the progress
 * model has no phase for: `SKIPPED` and `USER_DECLINED` are the
 * candidate's own decisions, and calling either `FAILED` would be a
 * verdict the backend refused to render.
 *
 * **An absent value is never zero.** `fit_score` is null when nothing
 * has scored the posting, and "no score" is not "0%". `salary` is
 * null when the posting never stated one, and "no salary" is not
 * "0". A funnel stage reports `count: null` when the schema cannot
 * measure it, and an unmeasured stage is not a stage that measured
 * nothing. These are value rules, so they live here rather than in a
 * component, and they are asserted at this level.
 */

import type { FunnelStage, JobSalary, JobSummary, MoneyPayload } from "@/lib/api";

/** Whether the URL the candidate would open is hosted by LinkedIn. */
export function isLinkedInApplication(
  job: Pick<JobSummary, "url" | "apply_url">,
): boolean {
  const destination = job.apply_url ?? job.url;
  try {
    const host = new URL(destination).hostname.toLowerCase().replace(/\.$/, "");
    return (
      host === "linkedin.com" ||
      host.endsWith(".linkedin.com") ||
      host === "linkedin.cn" ||
      host.endsWith(".linkedin.cn")
    );
  } catch {
    return false;
  }
}

/* -------------------------------------------------------------------------- */
/* Job phases                                                                  */
/* -------------------------------------------------------------------------- */

export const JOB_PHASES = [
  "NEW",
  "SHORTLISTED",
  "SKIPPED",
  "READY_TO_APPLY",
  "APPLIED",
] as const;

export type JobPhase = (typeof JOB_PHASES)[number];

/** The badge tones of `components/ui/status-badge`. */
export type PhaseTone =
  | "neutral"
  | "info"
  | "progress"
  | "ready"
  | "action"
  | "success"
  | "uncertain"
  | "danger";

/**
 * What the candidate can do about a job in one phase. This is the
 * allow-list the card and the details screen both read, so an action
 * that is not offered here cannot be rendered by either.
 */
export type JobAction =
  | "VIEW"
  | "PREPARE"
  | "SHORTLIST"
  | "UNSHORTLIST"
  | "SKIP"
  | "RESTORE"
  | "EXCLUDE_COMPANY"
  | "OPEN_POSTING"
  | "REVIEW_APPLICATION";

/**
 * One phase, as a discriminated union: each variant carries only what
 * is true of that phase, so a reader of the type learns more than the
 * name. `NEW` is shortlistable, `SHORTLISTED` is not; `SKIPPED` is
 * restorable; `READY_TO_APPLY` has an application to review; `APPLIED`
 * is terminal.
 */
export type JobPhaseState =
  | {
      readonly kind: "NEW";
      readonly label: string;
      readonly tone: PhaseTone;
      readonly shortlistable: true;
      readonly actions: readonly JobAction[];
    }
  | {
      readonly kind: "SHORTLISTED";
      readonly label: string;
      readonly tone: PhaseTone;
      readonly shortlistable: false;
      readonly actions: readonly JobAction[];
    }
  | {
      readonly kind: "SKIPPED";
      readonly label: string;
      readonly tone: PhaseTone;
      readonly restorable: true;
      readonly actions: readonly JobAction[];
    }
  | {
      readonly kind: "READY_TO_APPLY";
      readonly label: string;
      readonly tone: PhaseTone;
      readonly reviewable: true;
      readonly actions: readonly JobAction[];
    }
  | {
      readonly kind: "APPLIED";
      readonly label: string;
      readonly tone: PhaseTone;
      readonly terminal: true;
      readonly actions: readonly JobAction[];
    };

/**
 * The state of one phase. The switch has no `default` arm: a phase
 * added to `JOB_PHASES` without a description here fails the build
 * rather than rendering an undescribed card.
 */
export function jobPhaseState(phase: JobPhase): JobPhaseState {
  switch (phase) {
    case "NEW":
      return {
        kind: "NEW",
        label: "New",
        tone: "info",
        shortlistable: true,
        actions: ["VIEW", "PREPARE", "SHORTLIST", "SKIP", "EXCLUDE_COMPANY"],
      };
    case "SHORTLISTED":
      return {
        kind: "SHORTLISTED",
        label: "Shortlisted",
        tone: "action",
        shortlistable: false,
        actions: ["VIEW", "PREPARE", "UNSHORTLIST"],
      };
    case "SKIPPED":
      return {
        kind: "SKIPPED",
        label: "Skipped",
        tone: "neutral",
        restorable: true,
        actions: ["VIEW", "RESTORE", "EXCLUDE_COMPANY"],
      };
    case "READY_TO_APPLY":
      return {
        kind: "READY_TO_APPLY",
        label: "Ready to apply",
        tone: "ready",
        reviewable: true,
        actions: ["VIEW", "PREPARE", "REVIEW_APPLICATION", "OPEN_POSTING"],
      };
    case "APPLIED":
      return {
        kind: "APPLIED",
        label: "Applied",
        tone: "success",
        terminal: true,
        actions: ["VIEW", "OPEN_POSTING"],
      };
  }
}

/**
 * `jobs.status` -> the phase a candidate reads. `null` for a status
 * this model does not know: the screen renders the status' own name
 * rather than inventing a phase for it.
 */
const JOB_STATUS_PHASES: Readonly<Record<string, JobPhase>> = {
  DISCOVERED: "NEW",
  NORMALIZED: "NEW",
  ENRICHED: "NEW",
  SCORED: "NEW",
  SHORTLISTED: "SHORTLISTED",
  REJECTED: "SKIPPED",
  EXPIRED: "SKIPPED",
  WITHDRAWN: "SKIPPED",
  APPLIED: "APPLIED",
};

export function jobPhase(status: string): JobPhase | null {
  return JOB_STATUS_PHASES[status] ?? null;
}

/* -------------------------------------------------------------------------- */
/* Application phases                                                          */
/* -------------------------------------------------------------------------- */

export const APPLICATION_PHASES = [
  "DRAFT",
  "PREPARING",
  "IN_PROGRESS",
  "NEEDS_INPUT",
  "READY_FOR_REVIEW",
  "SUBMITTING",
  "SUBMITTED",
  "FAILED",
] as const;

export type ApplicationPhase = (typeof APPLICATION_PHASES)[number];

/** One application phase: its label, tone and whether only a person can move it. */
export interface ApplicationPhaseState {
  readonly kind: ApplicationPhase;
  readonly label: string;
  readonly tone: PhaseTone;
  /** True when the run has stopped and the candidate is the only party who can clear it. */
  readonly needsCandidate: boolean;
}

/**
 * `applications.status` -> the phase a candidate reads.
 *
 * `null` for the terminal outcomes the progress model has no phase
 * for. `SKIPPED` and `USER_DECLINED` are decisions the candidate
 * made, `DUPLICATE`, `REJECTED` and `EXPIRED` are outcomes the vendor
 * decided; none of them is a failure, so none is reported as one.
 */
const APPLICATION_STATUS_PHASES: Readonly<Record<string, ApplicationPhase>> = {
  DISCOVERED: "DRAFT",
  PLANNING: "DRAFT",
  PREPARING: "PREPARING",
  GATHERING_CONTEXT: "IN_PROGRESS",
  GENERATING_ANSWERS: "IN_PROGRESS",
  VALIDATING: "IN_PROGRESS",
  BLOCKED: "NEEDS_INPUT",
  SUBMISSION_UNCERTAIN: "NEEDS_INPUT",
  READY_FOR_REVIEW: "READY_FOR_REVIEW",
  SUBMITTING: "SUBMITTING",
  SUBMITTED: "SUBMITTED",
  FAILED: "FAILED",
};

export function applicationPhase(status: string): ApplicationPhase | null {
  return APPLICATION_STATUS_PHASES[status] ?? null;
}

const APPLICATION_PHASE_STATES: Readonly<
  Record<ApplicationPhase, ApplicationPhaseState>
> = {
  DRAFT: { kind: "DRAFT", label: "Draft", tone: "neutral", needsCandidate: false },
  PREPARING: {
    kind: "PREPARING",
    label: "Preparing",
    tone: "progress",
    needsCandidate: false,
  },
  IN_PROGRESS: {
    kind: "IN_PROGRESS",
    label: "In progress",
    tone: "progress",
    needsCandidate: false,
  },
  NEEDS_INPUT: {
    kind: "NEEDS_INPUT",
    label: "Needs your input",
    tone: "uncertain",
    needsCandidate: true,
  },
  READY_FOR_REVIEW: {
    kind: "READY_FOR_REVIEW",
    label: "Ready for review",
    tone: "ready",
    needsCandidate: true,
  },
  SUBMITTING: {
    kind: "SUBMITTING",
    label: "Submitting",
    tone: "progress",
    needsCandidate: false,
  },
  SUBMITTED: {
    kind: "SUBMITTED",
    label: "Submitted",
    tone: "success",
    needsCandidate: false,
  },
  FAILED: { kind: "FAILED", label: "Failed", tone: "danger", needsCandidate: true },
};

export function applicationPhaseState(phase: ApplicationPhase): ApplicationPhaseState {
  return APPLICATION_PHASE_STATES[phase];
}

/**
 * A status with no phase, described by its own name.
 *
 * Used for both vocabularies: the label is the status rendered as
 * prose, and the tone is neutral because the screen does not know
 * enough to grade it. This is why an unknown status still renders
 * something truthful rather than nothing or a guess.
 *
 * The action set is deliberately the two that are always safe: look
 * at the posting, and open the posting where it was published. Any
 * other action asserts something about the posting's lifecycle that
 * this screen does not know.
 */
export interface UnrecognisedStatus {
  readonly label: string;
  readonly tone: PhaseTone;
  readonly actions: readonly JobAction[];
}

export function describeUnrecognisedStatus(status: string): UnrecognisedStatus {
  return {
    label: sentenceCase(status),
    tone: "neutral",
    actions: ["VIEW", "OPEN_POSTING"],
  };
}

/* -------------------------------------------------------------------------- */
/* Absent is not zero                                                           */
/* -------------------------------------------------------------------------- */

/**
 * The fit score, or the fact that nothing has scored this posting.
 *
 * `0` is a real measurement — nothing in the CV matched — so it
 * renders as a measurement. `null` means no analysis exists, and it
 * renders as that.
 */
export function fitScoreLabel(score: number | null): string {
  if (score === null) return "Not scored yet";
  return `${Math.round(score)}% fit`;
}

/**
 * The range a salary can be quoted as, or null when there is none.
 *
 * Three ways a posting discloses nothing, and all three are null
 * rather than a zero:
 *  - `salary` is null — the posting disclosed nothing at all;
 *  - the figures are present but both ends are absent — nothing was
 *    stated, only the shape of the field;
 *  - `state` is `SALARY_UNKNOWN` — the pipeline read no salary text.
 *
 * Either end alone is a disclosure: a stated maximum with no minimum
 * is an open-ended range, and reporting it as "Salary not stated"
 * under-reports what the posting said. So every branch below returns
 * the range as soon as *one* end is present, and the open end stays
 * null for the label to quote honestly.
 *
 * The figures are preferred from `original` (what the posting said),
 * falling back to the annual projection and then the monthly one.
 * `converted` is never used as a display range: it is absent whenever
 * no rate was available, and a converted figure is not what the
 * posting stated.
 */
export function salaryRange(salary: JobSalary | null): SalaryRange | null {
  if (salary === null) return null;
  if (salary.state === "SALARY_UNKNOWN") return null;
  const original = salary.original;
  if (original.min !== null || original.max !== null) {
    return {
      min: original.min,
      max: original.max,
      currency:
        original.min?.currency ?? original.max?.currency ?? original.currency ?? "",
      period: original.period,
      state: salary.state,
    };
  }
  const annual = salary.normalized.annual;
  if (annual !== null && (annual.min !== null || annual.max !== null)) {
    return {
      min: annual.min,
      max: annual.max,
      currency: annual.min?.currency ?? annual.max?.currency ?? "",
      period: "YEAR",
      state: salary.state,
    };
  }
  const monthly = salary.normalized.monthly;
  if (monthly !== null && (monthly.min !== null || monthly.max !== null)) {
    return {
      min: monthly.min,
      max: monthly.max,
      currency: monthly.min?.currency ?? monthly.max?.currency ?? "",
      period: "MONTH",
      state: salary.state,
    };
  }
  return null;
}

/**
 * Whether the salary's own lifecycle says the figure has aged out.
 *
 * `SALARY_STALE` is the pipeline reporting that it read a figure it no
 * longer trusts — the posting was re-read and the number moved, or the
 * normalization is older than the posting. A stale figure rendered as
 * though it were fresh is the most expensive kind of wrong on this
 * screen, so the state is surfaced rather than inferred from the age
 * of a timestamp the client cannot see.
 */
export function salaryIsStale(salary: JobSalary | null): boolean {
  return salary !== null && salary.state === "SALARY_STALE";
}

/** One quoted range: either end may be absent, because a range may be open. */
export interface SalaryRange {
  readonly min: MoneyPayload | null;
  readonly max: MoneyPayload | null;
  readonly currency: string;
  readonly period: string;
  readonly state: string;
}

/**
 * A salary, or the fact that the posting never stated one.
 *
 * A range with one open end is quoted the way a human quotes it
 * ("From …" / "Up to …") rather than with an invented bound, because
 * inventing the missing end is the same claim as rendering a null as
 * a zero.
 */
export function salaryLabel(salary: JobSalary | null): string {
  const range = salaryRange(salary);
  if (range === null) return "Salary not stated";
  const cadence = periodLabel(range.period);
  const currency = range.currency ? ` ${range.currency}` : "";
  if (range.min !== null && range.max !== null) {
    return `${formatAmount(range.min.amount)} – ${formatAmount(range.max.amount)}${currency} ${cadence}`;
  }
  if (range.min !== null) {
    return `From ${formatAmount(range.min.amount)}${currency} ${cadence}`;
  }
  if (range.max !== null) {
    return `Up to ${formatAmount(range.max.amount)}${currency} ${cadence}`;
  }
  return "Salary not stated";
}

/**
 * Group an amount's integer part for reading, leaving the digits
 * exactly as the backend sent them.
 *
 * The amount arrives as a decimal string precisely so it cannot drift,
 * so it is never parsed into a float and re-rendered: `parseFloat` on
 * a value large enough to lose a digit would print a salary the
 * posting never quoted.
 */
export function formatAmount(amount: string): string {
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(amount.trim());
  if (!match) return amount;
  const [, sign, whole, fraction] = match;
  const grouped = (whole ?? "").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${sign ?? ""}${grouped}${fraction === undefined ? "" : `.${fraction}`}`;
}

function periodLabel(period: string): string {
  const key = period.trim().toLowerCase();
  switch (key) {
    case "hour":
    case "hourly":
      return "per hour";
    case "day":
    case "daily":
      return "per day";
    case "week":
    case "weekly":
      return "per week";
    case "month":
    case "monthly":
      return "per month";
    case "year":
    case "yearly":
    case "annual":
      return "per year";
    default:
      // The backend's own vocabulary for a cadence nobody could read.
      // It is named rather than guessed into a period, because a wrong
      // cadence turns a monthly figure into an annual one.
      return `per ${sentenceCase(period).toLowerCase()}`;
  }
}

/* -------------------------------------------------------------------------- */
/* Funnel stages (spec §55)                                                     */
/* -------------------------------------------------------------------------- */

/** How one funnel stage renders, and whether its number exists at all. */
export interface FunnelStageView {
  readonly stage: string;
  /** What the candidate reads in the count column. */
  readonly value: string;
  /** False when the stage could not be measured; its number does not exist. */
  readonly measurable: boolean;
  /** The number itself, verbatim, or null when there is none. */
  readonly count: number | null;
  /** The statuses the number counts, so the row is answerable. */
  readonly statuses: readonly string[];
  /** Why the stage is unmeasured, when the backend said. */
  readonly note?: string;
}

/**
 * Render one funnel stage honestly.
 *
 * The stage is measurable only when the backend says it is supported
 * *and* sent a number. A `null` count is never rendered as `0`: the
 * discovery pipeline persists no filtered-out posting, so the
 * `filtered` stage has no row set to count, and printing a zero
 * there would claim a measurement nobody took. The backend's `note`
 * is carried through verbatim so the reason reaches the reader.
 */
export function funnelStageView(stage: FunnelStage): FunnelStageView {
  const measurable = stage.supported && stage.count !== null;
  return {
    stage: stage.stage,
    value: measurable ? String(stage.count) : "Not measurable",
    measurable,
    count: measurable ? stage.count : null,
    statuses: stage.statuses,
    ...(stage.note ? { note: stage.note } : {}),
  };
}

/* -------------------------------------------------------------------------- */
/* Labels                                                                       */
/* -------------------------------------------------------------------------- */

/**
 * Sentence case, not Title Case: `READY_FOR_REVIEW` is a database
 * enum, and a label a candidate reads as prose starts its first word
 * and stops capitalising the rest.
 */
export function sentenceCase(value: string): string {
  return value
    .split("_")
    .filter((word) => word.length > 0)
    .map((word, index) =>
      index === 0
        ? word.charAt(0).toUpperCase() + word.slice(1).toLowerCase()
        : word.toLowerCase(),
    )
    .join(" ");
}

/** "READY_FOR_REVIEW" -> "Ready for review". */
export function formatStatus(status: string): string {
  return sentenceCase(status);
}

/** "https://boards.example.test" -> "example.test". */
/** Known source kinds and the name a candidate recognises for them. */
const SOURCE_NAMES: Record<string, string> = {
  greenhouse: "Greenhouse",
  lever: "Lever",
  ashby: "Ashby",
  bamboohr: "BambooHR",
  teamtailor: "Teamtailor",
  remotive: "Remotive",
  arbeitnow: "Arbeitnow",
  remoteok: "Remote OK",
  linkedin: "LinkedIn",
  serpapi_google_jobs: "Google Jobs",
  mcp: "MCP",
  generic: "Web",
};

export function formatSource(source: string): string {
  const known = SOURCE_NAMES[source];
  if (known !== undefined) return known;
  const withoutScheme = source.replace(/^https?:\/\//, "");
  return withoutScheme.split("/")[0] || source;
}

/** An ISO timestamp -> "Oct 3, 2026"; null stays "Not stated". */
export function formatDate(iso: string | null): string {
  if (iso === null) return "Not stated";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "Not stated";
  return date.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

/* -------------------------------------------------------------------------- */
/* Multi-job selection (Plan 42)                                              */
/* -------------------------------------------------------------------------- */

export interface MultiSelectState {
  readonly isSelectMode: boolean;
  readonly selectedIds: ReadonlySet<string>;
}

export const INITIAL_MULTI_SELECT_STATE: MultiSelectState = {
  isSelectMode: false,
  selectedIds: new Set<string>(),
};

export function toggleSelectMode(current: MultiSelectState): MultiSelectState {
  return {
    isSelectMode: !current.isSelectMode,
    selectedIds: !current.isSelectMode ? current.selectedIds : new Set<string>(),
  };
}

export function toggleJobSelected(
  current: MultiSelectState,
  jobId: string,
): MultiSelectState {
  const next = new Set(current.selectedIds);
  if (next.has(jobId)) {
    next.delete(jobId);
  } else {
    next.add(jobId);
  }
  return {
    ...current,
    selectedIds: next,
  };
}

export function selectAllJobs(
  current: MultiSelectState,
  jobIds: readonly string[],
): MultiSelectState {
  const next = new Set(current.selectedIds);
  for (const id of jobIds) {
    next.add(id);
  }
  return {
    isSelectMode: true,
    selectedIds: next,
  };
}

export function clearJobSelection(current: MultiSelectState): MultiSelectState {
  return {
    ...current,
    selectedIds: new Set<string>(),
  };
}
