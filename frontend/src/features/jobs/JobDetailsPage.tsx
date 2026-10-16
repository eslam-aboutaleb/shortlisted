/**
 * The job details screen (spec §40).
 *
 * One posting in full. Every section the spec names is its own
 * landmark, so a screen reader can jump to the part a candidate wants
 * ("why does this match?" / "what does it ask for?") rather than
 * reading the posting top to bottom.
 *
 * The claims this screen is careful about:
 *
 *  - **A posting with no stated salary says so.** `salary: null` and a
 *    `SALARY_UNKNOWN` payload both mean the posting disclosed nothing,
 *    and both render "Salary not stated" — never a zero.
 *  - **An application complexity is never invented.** Complexity is
 *    produced when a plan is built, so with no application the screen
 *    says "Not assessed yet" instead of a number or a band guessed
 *    from the posting.
 *  - **An application status comes from the application, not from the
 *    posting.** The status vocabulary of spec §74 maps the persisted
 *    status onto a phase; a status the model has no phase for renders
 *    as its own name rather than being called a failure.
 *  - **A refusal is shown as the backend wrote it.** Excluding a
 *    company writes the preferences; if that write is refused, the
 *    screen repeats the `detail` and the `rule` and does not claim the
 *    company was excluded.
 *  - **A dismissal is a decision about the candidate, never about the
 *    posting.** "Not interested" is written to its own endpoint and the
 *    reads that honour it are invalidated, so the decision belongs to
 *    the server and survives a reload. The posting itself is unchanged,
 *    and a write the server refuses says so rather than claiming the
 *    posting was dismissed.
 */

import { useState } from "react";
import { Link, useRouterState } from "@tanstack/react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { PageHeader } from "@/components/layout/AppShell";
import { ErrorState, LoadingState } from "@/components/ui/page-states";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { StatusBadge } from "@/components/ui/status-badge";
import { ReadinessNotice } from "@/features/shared/ReadinessNotice";
import { JobResumeCoach } from "@/features/resumes/JobResumeCoach";
import { ApiProblem, api, type SettingsPayload } from "@/lib/api";

import {
  applicationPhase,
  applicationPhaseState,
  describeUnrecognisedStatus,
  fitScoreLabel,
  formatDate,
  formatSource,
  salaryLabel,
  sentenceCase,
  isLinkedInApplication,
  jobPhase,
  jobPhaseState,
} from "./state";
import {
  useAutoFillApplication,
  useClearNotInterested,
  useMarkNotInterested,
  usePrepareApplication,
} from "./queries";

export function JobDetailsPage() {
  const pathname = useRouterState({ select: (state) => state.location.pathname });
  const jobId = parseJobId(pathname);
  const job = useQuery({
    queryKey: ["job", jobId ?? ""],
    queryFn: () => api.getJob(jobId as string),
    enabled: jobId !== null,
    staleTime: 30_000,
  });
  const application = useApplicationFor(jobId);
  const prepare = usePrepareApplication();
  const autoFill = useAutoFillApplication();
  const [excluding, setExcluding] = useState(false);
  // The candidate's own switch for the next auto-fill: filled, screenshotted,
  // and stopped short of the submit control. Per request rather than a
  // preference, so nothing here remembers it after the run.
  const [dryRun, setDryRun] = useState(false);

  if (jobId === null) {
    return (
      <>
        <PageHeader title="Job details" description="One posting in full." />
        <p role="alert" className="rounded-lg border border-status-danger p-4 text-sm">
          This URL names no posting, so there is nothing to show.
        </p>
      </>
    );
  }

  const posting = job.data;
  const linkedInApplication = posting ? isLinkedInApplication(posting) : false;
  const canCreateApplication =
    !application.isPending &&
    application.error === null &&
    application.data === null &&
    !prepare.isSuccess &&
    !autoFill.isSuccess;

  return (
    <>
      <PageHeader
        title="Job details"
        description="One posting, its fit analysis, and what you can do about it."
      />
      <ReadinessNotice />

      {job.isPending ? <LoadingState label="Loading job details" /> : null}
      {job.error ? <ErrorState error={job.error} /> : null}

      {posting ? (
        <>
          <PostingHeader job={posting} />
          <ApplicationStatusSection
            jobId={posting.id}
            application={application.data ?? null}
          />
          {application.error ? (
            <p
              role="alert"
              className="mt-3 rounded-md border border-status-danger p-3 text-sm"
            >
              Application history could not be loaded, so creating another application is
              temporarily disabled. Try reloading this page.
            </p>
          ) : null}
          <AnalysisSection
            explanations={posting.explanations}
            strengths={posting.strengths}
            gaps={posting.gaps}
          />
          <JobResumeCoach job={posting} />
          <RequirementsSection job={posting} />
          <DescriptionSection text={posting.description_text} />

          {prepare.error ? (
            <div
              role="alert"
              className="mt-6 rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
            >
              <p className="font-semibold">
                {prepare.error instanceof ApiProblem && prepare.error.isBlocked
                  ? "Blocked by policy"
                  : "The application could not be prepared"}
              </p>
              <p className="mt-1">
                {prepare.error instanceof ApiProblem
                  ? prepare.error.message
                  : "The application could not be prepared."}
              </p>
              {prepare.error instanceof ApiProblem && prepare.error.rule ? (
                <p className="mt-1 text-xs text-muted-safe">
                  Rule: <code>{prepare.error.rule}</code>
                </p>
              ) : null}
            </div>
          ) : null}
          {prepare.isSuccess ? (
            <p
              role="status"
              className="mt-6 rounded-md border border-status-action bg-status-action-surface p-3 text-sm"
            >
              Prepared an application for this posting. Nothing is submitted until you
              approve it on the review screen.{" "}
              <Link
                to={`/applications/${prepare.data.application_id}/review` as never}
                className="font-medium underline-offset-4 hover:underline"
              >
                Review it now <span aria-hidden="true">→</span>
              </Link>
            </p>
          ) : null}

          {autoFill.error ? (
            <div
              role="alert"
              className="mt-4 rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
            >
              <p className="font-semibold">The form could not be filled</p>
              <p className="mt-1">
                {autoFill.error instanceof ApiProblem
                  ? autoFill.error.message
                  : autoFill.error instanceof Error
                    ? autoFill.error.message
                    : "The application could not be filled."}
              </p>
              {autoFill.error instanceof ApiProblem && autoFill.error.rule ? (
                <p className="mt-1 text-xs text-muted-safe">
                  Rule: <code>{autoFill.error.rule}</code>
                </p>
              ) : null}
            </div>
          ) : null}
          {autoFill.data ? (
            <div
              role="status"
              className="mt-4 rounded-lg border border-status-action bg-status-action-surface p-4 text-sm"
            >
              <p className="font-semibold">
                {autoFill.data.pause
                  ? "The site needs your help"
                  : autoFill.data.dry_run
                    ? "The dry run is ready for your review"
                    : autoFill.data.status === "READY_FOR_REVIEW"
                      ? "The form is ready for your review"
                      : "The application needs your attention"}
              </p>
              <p className="mt-1">
                {autoFill.data.pause?.prompt ??
                  (autoFill.data.dry_run
                    ? "Nothing was submitted. Read the screenshots of the filled form, then retry the application to run it for real."
                    : "The agent stopped before submission. Review the answers and approve the application yourself.")}
              </p>
              <Link
                to={
                  `/applications/${autoFill.data.application_id}/${autoFill.data.pause ? "browser" : "review"}` as never
                }
                className="mt-3 inline-flex font-medium underline-offset-4 hover:underline"
              >
                {autoFill.data.pause ? "Continue in browser" : "Review application"}{" "}
                <span aria-hidden="true" className="ml-1">
                  →
                </span>
              </Link>
            </div>
          ) : null}

          <div className="mt-6 flex flex-wrap gap-2 border-t border-border-subtle pt-4">
            {canCreateApplication ? (
              linkedInApplication ? (
                <a
                  href={posting.apply_url ?? posting.url}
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
                    disabled={prepare.isPending || autoFill.isPending}
                    onClick={() => prepare.mutate(posting)}
                    className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
                  >
                    {prepare.isPending ? "Preparing…" : "Prepare application"}
                  </button>
                  <button
                    type="button"
                    disabled={prepare.isPending || autoFill.isPending}
                    onClick={() => autoFill.mutate({ job: posting, dryRun })}
                    aria-describedby="auto-fill-help dry-run-help"
                    className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken disabled:opacity-50"
                  >
                    {autoFill.isPending
                      ? dryRun
                        ? "Running dry run…"
                        : "Filling application…"
                      : "Auto-fill to review"}
                  </button>
                  <label
                    htmlFor={`dry-run-${posting.id}`}
                    className="flex items-center gap-2 text-sm text-secondary"
                  >
                    <input
                      id={`dry-run-${posting.id}`}
                      type="checkbox"
                      checked={dryRun}
                      onChange={(event) => setDryRun(event.target.checked)}
                      aria-describedby="dry-run-help"
                    />
                    Dry run (never submits)
                  </label>
                  <p
                    id="dry-run-help"
                    className="w-full text-xs text-muted-safe"
                    hidden={!dryRun}
                  >
                    The form is filled and the review page is screenshotted, then the run
                    stops. Nothing is sent to the employer, so you can read exactly what
                    would have been submitted before it is.
                  </p>
                </>
              )
            ) : null}
            {!linkedInApplication ? (
              <a
                href={posting.apply_url ?? posting.url}
                target="_blank"
                rel="noreferrer noopener"
                className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
              >
                Open external application
              </a>
            ) : null}
            <button
              type="button"
              onClick={() => setExcluding(true)}
              className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
            >
              Exclude company
            </button>
          </div>
          {canCreateApplication ? (
            linkedInApplication ? (
              <p className="mt-2 rounded-md border border-border-subtle bg-surface-sunken p-3 text-xs leading-5 text-secondary">
                LinkedIn does not allow third-party tools to automate its website. Sign in
                and complete Easy Apply on LinkedIn yourself. The agent can fill and
                review supported external ATS forms, where it pauses for your input when
                an answer is unclear.
              </p>
            ) : (
              <p id="auto-fill-help" className="mt-2 text-xs leading-5 text-muted-safe">
                Auto-fill completes supported fields from your CV and approved answers. It
                pauses for questions it cannot resolve, then stops for your review; you
                approve each application before it is sent.
              </p>
            )
          ) : null}

          <NotInterestedSection job={posting} />

          <ExcludeCompanyDialog
            open={excluding}
            company={posting.company}
            jobId={posting.id}
            onOpenChange={setExcluding}
          />
        </>
      ) : null}
    </>
  );
}

/** "…/jobs/example-job" -> "example-job"; null when the path names none. */
function parseJobId(pathname: string): string | null {
  const match = /^\/jobs\/([^/?#]+)\/?$/.exec(pathname);
  return match?.[1] ? decodeURIComponent(match[1]) : null;
}

type Posting = NonNullable<
  ReturnType<typeof api.getJob> extends Promise<infer T> ? T : never
>;

function PostingHeader({ job }: { job: Posting }) {
  const phase = jobPhase(job.status);
  const badge = phase ? jobPhaseState(phase) : describeUnrecognisedStatus(job.status);
  const location = job.location.filter((entry) => entry.trim().length > 0).join(", ");

  return (
    <section
      aria-labelledby="job-title"
      className="rounded-lg border border-border bg-raised p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id="job-title" className="text-xl font-semibold">
            {job.title}
          </h2>
          <p className="text-sm text-secondary">{job.company}</p>
        </div>
        <StatusBadge status={badge.tone}>{badge.label}</StatusBadge>
      </div>

      <dl className="mt-4 grid gap-x-8 gap-y-2 text-sm sm:grid-cols-2">
        <Row term="Location">{location === "" ? "Not stated" : location}</Row>
        <Row term="Salary">{salaryLabel(job.salary)}</Row>
        <Row term="Source">{formatSource(job.source)}</Row>
        <Row term="Posted">{formatDate(job.posted_at)}</Row>
        <Row term="Fit score">{fitScoreLabel(job.fit_score)}</Row>
      </dl>
    </section>
  );
}

function Row({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div className="flex gap-2">
      <dt className="shrink-0 text-secondary">{term}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/**
 * The application for this posting, if there is one.
 *
 * Read from the applications list rather than invented: the posting's
 * own payload says nothing about whether an application exists, so
 * asking is the only honest way to answer.
 */
function useApplicationFor(jobId: string | null) {
  const list = useQuery({
    queryKey: ["applications"],
    queryFn: () => api.listApplications(),
    enabled: jobId !== null,
    staleTime: 30_000,
  });
  const summary = list.data?.items.find((item) => item.job_id === jobId) ?? null;
  const detail = useQuery({
    queryKey: ["application", summary?.id ?? ""],
    queryFn: () => api.getApplication(summary?.id as string),
    enabled: summary !== null,
    staleTime: 30_000,
  });
  return {
    isPending: list.isPending,
    error: list.error,
    data:
      summary === null
        ? null
        : {
            id: summary.id,
            status: summary.status,
            blockedReason: summary.blocked_reason,
            complexity: detail.data?.plan.complexity ?? null,
            // The complexity is only reported once the application's
            // own payload has been read: the posting says nothing about
            // it, and a number fetched from nowhere is a guess.
            analysed: detail.data !== undefined,
          },
  };
}

function ApplicationStatusSection({
  jobId,
  application,
}: {
  readonly jobId: string;
  readonly application: {
    id: string;
    status: string;
    blockedReason: string | null;
    complexity: number | null;
    analysed: boolean;
  } | null;
}) {
  const phase = application ? applicationPhase(application.status) : null;
  const badge = phase
    ? applicationPhaseState(phase)
    : describeUnrecognisedStatus(application?.status ?? "NO_APPLICATION");

  return (
    <section
      aria-labelledby="job-application-heading"
      className="mt-6 rounded-lg border border-border-subtle p-4"
    >
      <h2 id="job-application-heading" className="text-base font-semibold">
        Application status
      </h2>
      {application === null ? (
        <p className="mt-2 text-sm text-secondary">
          No application for this posting yet. Preparing one creates a plan for you to
          review; it never submits.
        </p>
      ) : (
        <div className="mt-2 flex flex-col gap-2">
          <p className="flex items-center gap-2 text-sm">
            <StatusBadge status={badge.tone}>{badge.label}</StatusBadge>
            <Link
              to={`/applications/${application.id}/review` as never}
              className="text-sm font-medium text-status-info underline-offset-4 hover:underline"
            >
              {`Review ${application.id}`}
            </Link>
          </p>
          {application.blockedReason ? (
            <p className="text-sm text-status-danger">{application.blockedReason}</p>
          ) : null}
        </div>
      )}
      <dl className="mt-3 grid gap-x-8 gap-y-2 text-sm sm:grid-cols-2">
        <Row term="Application complexity">
          {/* Complexity is produced when a plan is built. Before that
              there is no figure, and printing one would be a
              measurement nobody took. */}
          {application?.analysed && application.complexity !== null
            ? String(application.complexity)
            : "Not assessed yet"}
        </Row>
      </dl>
      <p className="sr-only">{jobId}</p>
    </section>
  );
}

/**
 * Why the posting scored as it did.
 *
 * `explanations` is the stored analysis: nothing here is derived at
 * read time, so a posting with no analysis says so rather than
 * rendering an empty list that reads like "nothing matched".
 */
function AnalysisSection({
  explanations,
  strengths,
  gaps,
}: {
  readonly explanations: Posting["explanations"];
  readonly strengths: readonly string[];
  readonly gaps: readonly string[];
}) {
  const analysed = explanations.length > 0 || strengths.length > 0 || gaps.length > 0;

  return (
    <section aria-labelledby="job-why-heading" className="mt-6">
      <h2 id="job-why-heading" className="text-base font-semibold">
        Why this matches
      </h2>
      {!analysed ? (
        <p className="mt-2 text-sm text-secondary">
          No fit analysis stored for this posting yet. Nothing below is a judgement about
          the match.
        </p>
      ) : null}
      {explanations.length > 0 ? (
        <ul className="mt-2 flex flex-col gap-1 text-sm">
          {explanations.map((explanation, index) => (
            <li key={`${explanation.kind}-${index}`}>
              {/* One text node, so a screen reader and a text query
                  both see the kind and the line as the sentence they
                  are. */}
              {`${sentenceCase(explanation.kind)}: ${explanation.text}`}
            </li>
          ))}
        </ul>
      ) : null}

      <div className="mt-4 grid gap-4 sm:grid-cols-2">
        <BulletSection
          title="Your strengths"
          items={strengths}
          empty="No strengths recorded: nothing in the analysis matched this posting."
          marker="✓"
        />
        <BulletSection
          title="Potential gaps"
          items={gaps}
          empty="No gaps recorded: the analysis found nothing in this posting your CV does not cover."
          marker="⚠"
        />
      </div>
    </section>
  );
}

/**
 * One labelled list of the posting's strengths or gaps.
 *
 * The marker is a glyph *and* the heading, never a glyph alone: a
 * check and a warning triangle are not distinguishable in monochrome
 * or to a screen reader.
 */
function BulletSection({
  title,
  items,
  empty,
  marker,
}: {
  readonly title: string;
  readonly items: readonly string[];
  readonly empty: string;
  readonly marker: string;
}) {
  const headingId = `job-${title.toLowerCase().replace(/\s+/g, "-")}-heading`;
  return (
    <div role="region" aria-labelledby={headingId}>
      <h3 id={headingId} className="text-sm font-semibold">
        {title}
      </h3>
      {items.length === 0 ? (
        <p className="mt-1 text-sm text-secondary">{empty}</p>
      ) : (
        <ul aria-label={title} className="mt-1 flex flex-col gap-1 text-sm">
          {items.map((item) => (
            <li key={item}>
              <span aria-hidden="true">{marker} </span>
              {item}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function RequirementsSection({ job }: { job: Posting }) {
  return (
    <>
      <section aria-labelledby="job-requirements-heading" className="mt-6">
        <h2 id="job-requirements-heading" className="text-base font-semibold">
          Requirements
        </h2>
        <Requirements items={job.requirements} name="requirements" />
      </section>
      <section aria-labelledby="job-preferred-heading" className="mt-4">
        <h2 id="job-preferred-heading" className="text-base font-semibold">
          Preferred requirements
        </h2>
        <Requirements items={job.preferred_requirements} name="preferred requirements" />
      </section>
      <section aria-labelledby="job-technologies-heading" className="mt-4">
        <h2 id="job-technologies-heading" className="text-base font-semibold">
          Technologies
        </h2>
        <Requirements items={job.skills} name="technologies" />
      </section>
    </>
  );
}

function Requirements({ items, name }: { items: readonly string[]; name: string }) {
  if (items.length === 0) {
    return <p className="mt-1 text-sm text-secondary">{`No ${name} were captured.`}</p>;
  }
  return (
    <ul className="mt-1 list-disc pl-5 text-sm">
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  );
}

function DescriptionSection({ text }: { text: string }) {
  return (
    <section aria-labelledby="job-description-heading" className="mt-6">
      <h2 id="job-description-heading" className="text-base font-semibold">
        Full job description
      </h2>
      {text.trim() === "" ? (
        <p className="mt-1 text-sm text-secondary">
          No description was captured for this posting.
        </p>
      ) : (
        // Rendered as text: a job description is untrusted content and
        // must never become markup.
        <p className="mt-1 whitespace-pre-wrap text-sm">{text}</p>
      )}
    </section>
  );
}

/**
 * The candidate's own "not interested" decision about this posting.
 *
 * The decision is server state, not a filter over this browser's view:
 * it is written to its own endpoint and the reads that honour it — the
 * jobs list and the dashboard's recommendations — are invalidated, so a
 * dismissal survives a reload and an undo puts the posting back exactly
 * where it was. Nothing here removes a card locally, because a posting
 * that vanished and then came back on a failed write would be a claim
 * the server never made.
 *
 * One action is offered at a time, and which one is a fact read from
 * the posting rather than a flag this screen keeps: `not_interested`
 * is the decision as the server holds it.
 */
function NotInterestedSection({ job }: { job: Posting }) {
  const [reason, setReason] = useState("");
  const markNotInterested = useMarkNotInterested();
  const restoreInterest = useClearNotInterested();
  const decision = job.not_interested ?? null;
  const error = markNotInterested.error ?? restoreInterest.error;
  const pending = markNotInterested.isPending || restoreInterest.isPending;
  const headingId = `not-interested-heading-${job.id}`;

  return (
    <section
      aria-labelledby={headingId}
      className="mt-4 rounded-md border border-border-subtle bg-surface-sunken p-4 text-sm"
    >
      <h3 id={headingId} className="text-sm font-semibold">
        Not interested in this posting
      </h3>

      {decision === null ? (
        <>
          <p className="mt-2 text-secondary">
            Dismissing a posting is your decision, and the server remembers it: the
            posting stops appearing in your jobs list and the dashboard's recommendations,
            and stays out until you restore it. The posting itself is unchanged.
          </p>
          <label
            htmlFor={`not-interested-reason-${job.id}`}
            className="mt-3 block font-medium"
          >
            Why is it not for you? (optional)
          </label>
          <input
            id={`not-interested-reason-${job.id}`}
            type="text"
            value={reason}
            maxLength={500}
            onChange={(event) => setReason(event.target.value)}
            aria-describedby={`not-interested-reason-help-${job.id}`}
            className="mt-1 w-full rounded-md border border-border bg-raised px-3 py-1.5 text-sm"
          />
          <p
            id={`not-interested-reason-help-${job.id}`}
            className="mt-1 text-xs text-muted-safe"
          >
            The reason is stored with the decision. A blank answer records no reason at
            all.
          </p>
          <button
            type="button"
            disabled={pending}
            onClick={() => {
              // A blank reason is no reason at all, so it is left out of
              // the write rather than sent as an empty string.
              const trimmed = reason.trim();
              markNotInterested.mutate(
                { jobId: job.id, reason: trimmed === "" ? undefined : trimmed },
                { onSuccess: () => setReason("") },
              );
            }}
            className="mt-3 rounded-md border border-border bg-raised px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken disabled:opacity-50"
          >
            {markNotInterested.isPending
              ? "Saving…"
              : `Not interested in ${job.title} at ${job.company}`}
          </button>
        </>
      ) : (
        <div
          role="status"
          className="mt-2 rounded-md border border-border bg-raised p-3 text-sm"
        >
          <p className="font-semibold">You marked this posting not interested.</p>
          {decision.reason !== null ? (
            <p className="mt-1">Reason: {decision.reason}.</p>
          ) : null}
          {decision.decided_at !== null ? (
            <p className="mt-1 text-secondary">
              Decided on {formatDate(decision.decided_at)}.
            </p>
          ) : null}
          <p className="mt-1 text-secondary">
            The server remembers the decision, so this posting stays out of your jobs list
            and the dashboard's recommendations until you restore it. The posting itself
            is unchanged.
          </p>
          <button
            type="button"
            disabled={pending}
            onClick={() => restoreInterest.mutate(job.id)}
            className="mt-3 rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken disabled:opacity-50"
          >
            {restoreInterest.isPending
              ? "Restoring…"
              : `Restore ${job.title} at ${job.company}`}
          </button>
        </div>
      )}

      {error ? (
        <div
          role="alert"
          className="mt-3 rounded-md border border-status-danger bg-status-danger-surface p-3 text-sm"
        >
          <p className="font-semibold">
            That change could not be saved, so the posting is unchanged.
          </p>
          {error instanceof ApiProblem ? <p className="mt-1">{error.message}</p> : null}
        </div>
      ) : null}
    </section>
  );
}

/**
 * Exclude this posting's company.
 *
 * Excluding a company writes the search preferences, so it goes
 * through the same versioned write (and the same one-retry conflict
 * rule) as the settings page. The dialog names the company before the
 * write, because "Exclude company" on its own does not say whose
 * company.
 */
function ExcludeCompanyDialog({
  open,
  company,
  jobId,
  onOpenChange,
}: {
  readonly open: boolean;
  readonly company: string;
  readonly jobId: string;
  onOpenChange: (open: boolean) => void;
}) {
  const exclude = useExcludeCompany(company, jobId);
  return (
    <>
      <ConfirmDialog
        open={open}
        onOpenChange={onOpenChange}
        title={`Exclude ${company}?`}
        description={`Postings from ${company} are filtered out of future discovery. Other companies are unaffected, and nothing already discovered is deleted.`}
        confirmLabel="Exclude"
        onConfirm={() => exclude.mutate()}
      />
      {exclude.error ? (
        <div
          role="alert"
          className="mt-4 rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
        >
          <p className="font-semibold">
            {exclude.error instanceof ApiProblem && exclude.error.isBlocked
              ? "Blocked by policy"
              : "The company was not excluded"}
          </p>
          <p className="mt-1">
            {exclude.error instanceof ApiProblem
              ? exclude.error.message
              : "The company was not excluded."}
          </p>
          {exclude.error instanceof ApiProblem && exclude.error.rule ? (
            <p className="mt-1 text-xs text-muted-safe">
              Rule: <code>{exclude.error.rule}</code>
            </p>
          ) : null}
        </div>
      ) : null}
      {exclude.isSuccess ? (
        <p
          role="status"
          className="mt-4 rounded-md border border-status-action bg-status-action-surface p-3 text-sm"
        >
          {`${company} is now excluded from future searches. The posting itself is unchanged.`}
        </p>
      ) : null}
    </>
  );
}

/**
 * Write the excluded company into the stored preferences.
 *
 * Excluding a company writes the search preferences, so it goes
 * through the same versioned write — and the same one-retry conflict
 * rule — as the settings page. The rule is repeated here rather than
 * imported so this screen does not depend on the settings feature's
 * internals; it is two lines, and the alternative is a cross-feature
 * import of a private helper.
 */
function useExcludeCompany(company: string, jobId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const current = await api.getSettings();
      const names = current.excluded_companies.names.includes(company)
        ? current.excluded_companies.names
        : [...current.excluded_companies.names, company];
      const payload: SettingsPayload = {
        ...current,
        excluded_companies: { ...current.excluded_companies, names },
      };
      try {
        return await api.patchSettings(payload);
      } catch (error) {
        // Optimistic concurrency, exactly as on the settings page: one
        // retry against the version the API just reported.
        if (!(error instanceof ApiProblem) || error.status !== 409) throw error;
        const fresh = await api.getSettings();
        return api.patchSettings({ ...payload, version: fresh.version });
      }
    },
    onSuccess: (saved) => {
      client.setQueryData(["settings"], saved);
      void client.invalidateQueries({ queryKey: ["job", jobId] });
    },
  });
}
