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
 * **An action says what it does to this posting.** "Skip" alone on a
 * list of twenty is ambiguous; "Skip Senior Backend Engineer at
 * Example Labs" is not, and it is what a screen reader announces.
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
  readonly onSkip?: (job: JobSummary) => void;
  /** True while an action is in flight; disables every action. */
  readonly busy?: boolean;
  /**
   * True when this browser has skipped the posting. A skipped posting
   * is still on the candidate's jobs page — only this card's view
   * changed — so the card says so and offers to undo it.
   */
  readonly skipped?: boolean;
}

export function JobCard({
  job,
  onPrepare,
  onAutoFill,
  onShortlist,
  onUnshortlist,
  onSkip,
  busy = false,
  skipped = false,
}: JobCardProps) {
  const phase = skipped ? "SKIPPED" : jobPhase(job.status);
  const state = phase ? jobPhaseState(phase) : describeUnrecognisedStatus(job.status);
  const offers = state.actions;
  const analysed = job.strengths.length > 0 || job.gaps.length > 0;
  const linkedInApplication = isLinkedInApplication(job);

  return (
    <article
      aria-labelledby={`job-${job.id}-title`}
      className="rounded-lg border border-border bg-raised p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 id={`job-${job.id}-title`} className="text-base font-semibold">
            <Link
              to={`/jobs/${job.id}` as never}
              className="underline-offset-4 hover:underline"
            >
              {job.title}
            </Link>
          </h3>
          <p className="text-sm text-secondary">{job.company}</p>
          <p className="text-sm text-secondary">{describeLocation(job)}</p>
        </div>
        <div className="flex flex-col items-end gap-1">
          <StatusBadge status={state.tone}>{state.label}</StatusBadge>
          <span className="text-sm font-medium">{fitScoreLabel(job.fit_score)}</span>
        </div>
      </div>

      <dl className="mt-3 grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
        <div className="flex gap-2">
          <dt className="text-secondary">Salary</dt>
          <dd>{salaryLabel(job.salary)}</dd>
        </div>
        <div className="flex gap-2">
          <dt className="text-secondary">Source</dt>
          <dd>{formatSource(job.source)}</dd>
        </div>
      </dl>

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
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          {job.strengths.length > 0 ? (
            <ul aria-label="Strengths" className="flex flex-col gap-1 text-sm">
              {job.strengths.map((strength) => (
                <li key={strength}>✓ Strength: {strength}</li>
              ))}
            </ul>
          ) : null}
          {job.gaps.length > 0 ? (
            <ul aria-label="Potential gaps" className="flex flex-col gap-1 text-sm">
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

      <div className="mt-4 flex flex-wrap gap-2">
        <Link
          to={`/jobs/${job.id}` as never}
          className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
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
                className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover"
              >
                Open LinkedIn to apply
              </a>
            ) : (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onPrepare?.(job)}
                  className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
                >
                  Prepare application
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onAutoFill?.(job)}
                  className="rounded-md border border-accent px-3 py-1.5 text-sm font-medium text-primary hover:bg-accent-subtle disabled:opacity-50"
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
            className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken disabled:opacity-50"
          >
            Shortlist
          </button>
        ) : null}
        {offers.includes("UNSHORTLIST") ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => onUnshortlist?.(job)}
            className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken disabled:opacity-50"
          >
            Remove from shortlist
          </button>
        ) : null}
        {offers.includes("SKIP") ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => onSkip?.(job)}
            className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken disabled:opacity-50"
          >
            {`Skip ${job.title} at ${job.company}`}
          </button>
        ) : null}
        {offers.includes("RESTORE") ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => onSkip?.(job)}
            className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken disabled:opacity-50"
          >
            {`Put ${job.title} back in this list`}
          </button>
        ) : null}
      </div>

      {linkedInApplication ? (
        <p className="mt-3 rounded-md border border-border-subtle bg-surface-sunken p-3 text-xs leading-5 text-secondary">
          LinkedIn Easy Apply must be completed on LinkedIn. The agent will not sign in,
          scrape listings, or automate actions there. External ATS application links can
          still be filled and reviewed here.
        </p>
      ) : null}

      {skipped ? (
        <p className="mt-3 text-xs text-secondary">
          Skipped in this browser. The posting itself is unchanged and still on your jobs
          page; skipping filters this view, and it lasts until you reload.
        </p>
      ) : null}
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
