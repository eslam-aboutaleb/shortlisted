/**
 * The job card (spec §39, §40).
 *
 * One posting, dense enough to decide from: what it is, who wants
 * it, what it pays, how well it fits, what is missing, and what can
 * be done about it.
 *
 * Three rules shape the markup.
 *
 * **An absent value is never zero.** `fit_score: null` renders as
 * "Not scored yet" and `salary: null` as "Salary not stated". A zero
 * fit score *is* rendered, because a zero is a measurement — nothing
 * in the CV matched — and hiding it would be as dishonest as
 * inventing one.
 *
 * **A status is a label and a shape, never a hue.** The badge always
 * carries the phase's words, and a status the state model does not
 * know renders as its own name rather than being guessed into a
 * phase that would claim the candidate has not looked at it yet.
 *
 * **An action says what it does to this posting.** "Not interested"
 * alone on a list of twenty is ambiguous; "Not interested in Senior
 * Backend Engineer at Example Labs" is not, and it is what a screen
 * reader announces.
 */

import { Link } from "@tanstack/react-router";

import { StatusBadge } from "@/components/ui/status-badge";

import type { JobSummary } from "@/lib/api";

import {
  describeUnrecognisedStatus,
  fitScoreLabel,
  formatSource,
  jobPhase,
  jobPhaseState,
  salaryLabel,
  isLinkedInApplication,
  sentenceCase,
} from "./state";

export interface JobCardProps {
  readonly job: JobSummary;
  /** Called with the posting the candidate asked to prepare. */
  readonly onPrepare?: (job: JobSummary) => void;
  /** Starts the browser-assisted form fill and returns to review without submitting. */
  readonly onAutoFill?: (job: JobSummary) => void;
  readonly onShortlist?: (job: JobSummary) => void;
  readonly onUnshortlist?: (job: JobSummary) => void;
  /** Records the candidate's own "not interested" decision on the server. */
  readonly onNotInterested: (job: JobSummary) => void;
  /** Undoes that decision, putting the posting back in the list and recommendations. */
  readonly onRestoreInterest: (job: JobSummary) => void;
  /** Excludes the posting's company from every later search. Omit to hide the action. */
  readonly onExcludeCompany?: (job: JobSummary) => void;
  /** True while an action is in flight; disables every action. */
  readonly busy?: boolean;
  /** Multi-select mode enabled (Plan 42). */
  readonly selectable?: boolean;
  /** Whether this job card is currently selected. */
  readonly selected?: boolean;
  /** Callback when selection toggled. */
  readonly onToggleSelect?: (jobId: string) => void;
}

/**
 * The one- or two-letter tile that stands in for a company logo.
 *
 * The API does not store employer logos, so the card draws the tile
 * every job board reaches for instead (Wellfound, Teal): the company's
 * initials in a quiet accent square. It is decorative — the company's
 * name is written out immediately beside it — so assistive technology
 * skips it, and a posting whose employer is not named draws no tile at
 * all rather than a tile with a guessed glyph.
 */
function companyMonogram(company: string): string | null {
  const initials = company
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word[0]!.toUpperCase())
    .join("");
  return initials === "" ? null : initials;
}

export function JobCard({
  job,
  onPrepare,
  onAutoFill,
  onShortlist,
  onUnshortlist,
  onNotInterested,
  onRestoreInterest,
  onExcludeCompany,
  busy = false,
  selectable = false,
  selected = false,
  onToggleSelect,
}: JobCardProps) {
  // The phase is the posting's own: a dismissal is the candidate's
  // decision, remembered by the server, and it never rewrites what the
  // employer published.
  const phase = jobPhase(job.status);
  const state = phase ? jobPhaseState(phase) : describeUnrecognisedStatus(job.status);
  const offers = state.actions;
  const analysed = job.strengths.length > 0 || job.gaps.length > 0;
  const linkedInApplication = isLinkedInApplication(job);
  const decision = job.not_interested ?? null;
  const monogram = companyMonogram(job.company);

  return (
    <article
      aria-labelledby={`job-${job.id}-title`}
      aria-describedby={decision === null ? undefined : `job-${job.id}-not-interested`}
      className={`rounded-lg border bg-raised p-4 shadow-sm transition duration-150 hover:-translate-y-0.5 hover:border-border-strong hover:shadow-md sm:p-5 ${
        selected ? "border-primary ring-1 ring-primary" : "border-border-subtle"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-start gap-3 min-w-0">
          {selectable && (
            <input
              type="checkbox"
              aria-label={`Select ${job.title} at ${job.company}`}
              checked={selected}
              onChange={() => onToggleSelect?.(job.id)}
              className="mt-1 h-4 w-4 rounded border-border text-primary focus:ring-primary"
            />
          )}
          {monogram !== null ? (
            <span
              aria-hidden="true"
              className="mt-0.5 flex h-10 w-10 shrink-0 select-none items-center justify-center rounded-lg bg-accent-subtle text-sm font-semibold text-accent"
            >
              {monogram}
            </span>
          ) : null}
          <div className="min-w-0">
            <h3 id={`job-${job.id}-title`} className="text-base font-semibold">
              <Link
                to={`/jobs/${job.id}` as never}
                className="underline-offset-4 hover:underline"
              >
                {job.title}
              </Link>
            </h3>
            <p className="mt-1 text-sm font-medium text-secondary">{job.company}</p>
            <p className="mt-0.5 text-sm text-muted-safe">{describeLocation(job)}</p>
          </div>
        </div>
        <div className="flex flex-col items-end gap-1">
          <StatusBadge status={state.tone}>{state.label}</StatusBadge>
          {decision === null ? null : (
            <StatusBadge status="neutral">Not interested</StatusBadge>
          )}
          <span className="rounded-md bg-accent-subtle px-2 py-1 text-sm font-semibold text-accent tabular-nums">
            {fitScoreLabel(job.fit_score)}
          </span>
        </div>
      </div>

      <dl className="mt-4 grid gap-3 border-y border-border-subtle py-3 text-sm sm:grid-cols-2">
        <div className="flex flex-col gap-0.5">
          <dt className="text-xs font-medium uppercase tracking-wide text-muted-safe">
            Salary
          </dt>
          <dd className="font-medium">{salaryLabel(job.salary)}</dd>
          {job.salary_comparison ? (
            <dd className="text-xs text-secondary">
              <p>
                {
                  {
                    PASSES_CONFIRMED: "Meets stated minimum",
                    POSSIBLY_MATCHES: "Possibly matches minimum",
                    BELOW_MINIMUM: "Below minimum",
                    UNKNOWN: "Salary comparison unknown",
                  }[job.salary_comparison.classification]
                }
              </p>
              {job.salary_comparison.classification === "UNKNOWN" ? (
                <p>
                  {job.salary_comparison.reason.startsWith("fx_")
                    ? "FX not verified"
                    : "Salary undisclosed or not comparable"}
                </p>
              ) : null}
              {job.salary_comparison.fx_rate ? (
                <p>
                  FX: {job.salary_comparison.fx_rate.source} ·{" "}
                  {new Date(
                    job.salary_comparison.fx_rate.rate_timestamp,
                  ).toLocaleDateString()}
                </p>
              ) : null}
            </dd>
          ) : null}
        </div>
        <div className="flex flex-col gap-0.5">
          <dt className="text-xs font-medium uppercase tracking-wide text-muted-safe">
            Source
          </dt>
          <dd className="font-medium">{formatSource(job.source)}</dd>
        </div>
      </dl>

      {job.remote_eligibility ? (
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer font-medium">
            Residence:{" "}
            {job.remote_eligibility.status === "ELIGIBLE"
              ? "Verified eligible"
              : job.remote_eligibility.status === "CONFLICT"
                ? "Conflicting evidence"
                : "Requires verification"}{" "}
            · {job.remote_eligibility.candidate_country_iso2}
          </summary>
          <p>
            {job.remote_eligibility.source_name} ·{" "}
            {new Date(job.remote_eligibility.observed_at).toLocaleString()}
          </p>
          <a href={job.remote_eligibility.posting_url} target="_blank" rel="noreferrer">
            Employer posting evidence
          </a>
          {job.remote_eligibility.supporting_excerpts.map((text) => (
            <blockquote key={text} className="mt-1 border-l-2 border-border pl-2">
              {text}
            </blockquote>
          ))}
          <p>Work authorization requires separate verification.</p>
          {job.remote_eligibility.work_authorization_text ? (
            <p>{job.remote_eligibility.work_authorization_text}</p>
          ) : null}
        </details>
      ) : null}
      {job.easy_apply !== null ? (
        <p className="mt-2 text-xs text-secondary">
          {linkedInApplication
            ? job.easy_apply
              ? "LinkedIn Easy Apply · manual handoff"
              : "LinkedIn application · manual handoff"
            : job.easy_apply
              ? "Easy Apply listing"
              : "External application"}
        </p>
      ) : null}

      {analysed ? (
        <div className="mt-4 grid gap-3 sm:grid-cols-2">
          {job.strengths.length > 0 ? (
            <ul
              aria-label="Strengths"
              className="flex flex-col gap-1.5 rounded-md border border-border-subtle bg-canvas p-3 text-sm"
            >
              {job.strengths.map((strength) => (
                <li key={strength}>✓ Strength: {strength}</li>
              ))}
            </ul>
          ) : null}
          {job.gaps.length > 0 ? (
            <ul
              aria-label="Potential gaps"
              className="flex flex-col gap-1.5 rounded-md border border-status-action bg-status-action-surface p-3 text-sm"
            >
              {job.gaps.map((gap) => (
                <li key={gap}>⚠ Gap: {gap}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : (
        <p className="mt-3 text-sm text-secondary">
          No fit analysis stored for this posting yet.
        </p>
      )}

      <div className="mt-4 flex flex-wrap gap-2 border-t border-border-subtle pt-4">
        <Link
          to={`/jobs/${job.id}` as never}
          className="inline-flex min-h-10 items-center rounded-md border border-border-subtle bg-canvas px-3 py-2 text-sm font-medium transition-colors hover:bg-surface-hover"
        >
          View job
        </Link>
        {offers.includes("PREPARE") ? (
          <>
            {linkedInApplication ? (
              <a
                href={job.apply_url ?? job.url}
                target="_blank"
                rel="noreferrer noopener"
                className="inline-flex min-h-10 items-center rounded-md bg-accent px-3 py-2 text-sm font-medium text-accent-text shadow-sm transition-colors hover:bg-accent-hover"
              >
                Open LinkedIn to apply
              </a>
            ) : (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onPrepare?.(job)}
                  className="min-h-10 rounded-md bg-accent px-3 py-2 text-sm font-medium text-accent-text shadow-sm transition-colors hover:bg-accent-hover disabled:opacity-50"
                >
                  Prepare application
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onAutoFill?.(job)}
                  className="min-h-10 rounded-md border border-border-strong bg-canvas px-3 py-2 text-sm font-medium text-primary transition-colors hover:bg-accent-subtle disabled:opacity-50"
                  title="Fill supported fields from your verified CV, then stop for your review"
                >
                  Auto-fill to review
                </button>
              </>
            )}
          </>
        ) : null}
        {offers.includes("SHORTLIST") ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => onShortlist?.(job)}
            className="min-h-10 rounded-md border border-border-subtle bg-canvas px-3 py-2 text-sm font-medium transition-colors hover:bg-surface-hover disabled:opacity-50"
          >
            Shortlist
          </button>
        ) : null}
        {offers.includes("UNSHORTLIST") ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => onUnshortlist?.(job)}
            className="min-h-10 rounded-md border border-border-subtle bg-canvas px-3 py-2 text-sm font-medium transition-colors hover:bg-surface-hover disabled:opacity-50"
          >
            Remove from shortlist
          </button>
        ) : null}
        {onExcludeCompany !== undefined && job.company.trim() !== "" ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => onExcludeCompany(job)}
            className="min-h-10 rounded-md border border-border-subtle bg-canvas px-3 py-2 text-sm font-medium transition-colors hover:bg-surface-hover disabled:opacity-50"
          >
            {`Exclude ${job.company} from searches`}
          </button>
        ) : null}
        {decision === null ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => onNotInterested(job)}
            className="min-h-10 rounded-md border border-border-subtle bg-canvas px-3 py-2 text-sm font-medium transition-colors hover:bg-surface-hover disabled:opacity-50"
          >
            {`Not interested in ${job.title} at ${job.company}`}
          </button>
        ) : (
          <button
            type="button"
            disabled={busy}
            onClick={() => onRestoreInterest(job)}
            className="min-h-10 rounded-md border border-border-subtle bg-canvas px-3 py-2 text-sm font-medium transition-colors hover:bg-surface-hover disabled:opacity-50"
          >
            {`Restore ${job.title} at ${job.company}`}
          </button>
        )}
      </div>

      {linkedInApplication ? (
        <p className="mt-3 rounded-md border border-border-subtle bg-surface-sunken p-3 text-xs leading-5 text-secondary">
          LinkedIn Easy Apply must be completed on LinkedIn. The agent will not sign in,
          scrape listings, or automate actions there. External ATS application links can
          still be filled and reviewed here.
        </p>
      ) : null}

      {decision === null ? null : (
        <div className="mt-3 flex flex-col gap-1 text-xs text-secondary">
          <p id={`job-${job.id}-not-interested`}>
            {decision.reason === null
              ? "You marked this not interested."
              : `You marked this not interested: ${decision.reason}.`}
          </p>
          <p>
            The server remembers the decision across reloads, the posting itself is
            unchanged, and undoing it puts the posting back in your list and
            recommendations.
          </p>
        </div>
      )}
    </article>
  );
}

/**
 * "Cairo, Egypt · Full time" — the two facts every posting has and a
 * candidate scans for first. A posting that states neither says so
 * rather than rendering a separator with nothing around it.
 */
function describeLocation(job: JobSummary): string {
  const location = job.location.filter((entry) => entry.trim().length > 0);
  const employment =
    job.employment_type === null || job.employment_type === ""
      ? null
      : sentenceCase(job.employment_type);
  const parts = [location.length > 0 ? location.join(", ") : null, employment].filter(
    (part): part is string => part !== null,
  );
  if (parts.length === 0) return "No location or employment type stated";
  return parts.join(" · ");
}
