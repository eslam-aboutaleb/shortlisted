/**
 * The dashboard (spec §39).
 *
 * Five counts, the funnel, and the postings the ranking layer thinks
 * are worth the candidate's attention. Every number on this page is a
 * claim about the world, so the page is built so each claim can fail
 * loudly rather than quietly:
 *
 *  - **A card says what it counts.** `card_statuses` publishes the
 *    exact statuses behind every number, and the card renders them.
 *    "Needs your input" means *a person is waiting*, not *the run
 *    failed*; those two are different facts and the statuses are how
 *    a reader tells them apart without reading this file.
 *  - **An unmeasured stage is not a zero.** The `filtered` funnel
 *    stage cannot be counted, because nothing persists a filtered-out
 *    posting. It renders as "Not measurable" with the backend's own
 *    note, and never as `0`.
 *  - **An error is not an empty page.** When the summary cannot be
 *    read, no card is rendered at all: five zeroes would be five
 *    claims nobody made.
 *  - **An unhealthy API does not blank the page.** The readiness
 *    notice names the failure while the page's own data still shows,
 *    because the two are independent.
 *  - **A first run is offered, never enforced.** The panel above the
 *    search box names the setup steps that are left and links into the
 *    wizard; it disappears when setup is done, and it sits above the box
 *    rather than in front of it, so searching still works.
 *  - **"What needs your attention" counts nothing of its own.** The area
 *    copies the summary's numbers and the statuses behind them, and a
 *    status the summary does not publish produces no row at all.
 */

import { useRef, useEffect, useState } from "react";
import { Link } from "@tanstack/react-router";

import { PageHeader } from "@/components/layout/AppShell";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { ReadinessNotice } from "@/features/shared/ReadinessNotice";
import { StatusBadge } from "@/components/ui/status-badge";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiProblem, api, type SearchOverrides } from "@/lib/api";

import { fitScoreLabel, funnelStageView, sentenceCase } from "@/features/jobs/state";
import { dashboardCards, type DashboardCardView } from "@/features/jobs/types";
import { JobSearchBar } from "@/features/jobs/JobSearchBar";
// Its own module, not `SettingsPage`: a page module imported by another page
// cannot be code-split, so the dashboard's chunk would carry the settings form.
import { readSystemStop, type SystemStopState } from "@/features/settings/system-stop";

import { greetingAt } from "./greeting";
import { FirstRunPanel, SetupHint } from "./FirstRunPanel";
import { AttentionArea, AttentionLoading, AttentionRefusal } from "./AttentionArea";

export interface DashboardPageProps {
  /**
   * The moment to greet, injectable so the greeting is a function of
   * an hour rather than of whatever clock the test happens to run on.
   */
  readonly now?: Date;
}

export function DashboardPage({ now = new Date() }: DashboardPageProps = {}) {
  const summary = useQuery({
    queryKey: ["dashboard-summary"],
    queryFn: () => api.dashboardSummary(),
    staleTime: 30_000,
  });
  const startSearch = useSearchMutation();

  return (
    <>
      <PageHeader
        title="Dashboard"
        description="Search for a job, then watch it move from discovered to submitted."
      />
      <ReadinessNotice />

      <SystemStopNotice />

      {/*
        The first run goes here, above the search: a candidate who has not
        finished setup is told what is left before they are asked to
        search, and the box stays exactly where it was for the candidate
        who has.
      */}
      <FirstRunPanel />

      {/*
        The search is the page's first action, not a button in the corner of
        a header: a candidate arriving to find work starts by describing the
        work, so the box takes the space the header button used to.
      */}
      <div className="mb-6">
        <JobSearchBar
          onSearch={(overrides) => startSearch.mutate(overrides)}
          isSearching={startSearch.isPending}
        />
      </div>

      <p className="mb-4 text-sm text-secondary">{greetingAt(now)}.</p>

      <section
        aria-label="How your job search works"
        className="mb-8 grid gap-4 lg:grid-cols-2"
      >
        <div className="rounded-2xl border border-border bg-raised p-5 shadow-sm sm:p-6">
          <p className="text-xs font-semibold uppercase tracking-wide text-accent">
            Monitor
          </p>
          <h2 className="mt-2 text-lg font-semibold">Find new roles on a schedule</h2>
          <p className="mt-2 text-sm leading-6 text-secondary">
            Start a search here, or run the background worker and scheduler for recurring
            discovery. The schedule is set by your deployment; it defaults to every 30
            minutes.
          </p>
          <Link
            to="/settings"
            className="mt-4 inline-flex text-sm font-medium text-primary underline-offset-4 hover:underline"
          >
            Review search preferences{" "}
            <span aria-hidden="true" className="ml-1">
              →
            </span>
          </Link>
        </div>
        <div className="rounded-2xl border border-border bg-raised p-5 shadow-sm sm:p-6">
          <p className="text-xs font-semibold uppercase tracking-wide text-accent">
            Apply
          </p>
          <h2 className="mt-2 text-lg font-semibold">Choose how much help you want</h2>
          <p className="mt-2 text-sm leading-6 text-secondary">
            Prepare an application for review, or let the agent fill the form and bring it
            back to you. You review every answer and explicitly approve each submission.
          </p>
          <Link
            to="/jobs"
            className="mt-4 inline-flex text-sm font-medium text-primary underline-offset-4 hover:underline"
          >
            Browse matching jobs{" "}
            <span aria-hidden="true" className="ml-1">
              →
            </span>
          </Link>
        </div>
      </section>

      {summary.isPending ? <LoadingState label="Loading dashboard" /> : null}
      {summary.error ? <ErrorState error={summary.error} /> : null}

      {/*
        The attention area reads the same query, so it carries its own
        loading, refusal and content rather than borrowing the page's: the
        page's summary error names the failure for the whole read, and this
        one says which part of the page could not be counted.
      */}
      {summary.isPending ? <AttentionLoading /> : null}
      {summary.error ? <AttentionRefusal error={summary.error} /> : null}

      {startSearch.error ? <SearchRefusal error={startSearch.error} /> : null}
      {startSearch.data ? (
        <p
          role="status"
          className="mb-4 rounded-md border border-status-action bg-status-action-surface p-3 text-sm"
        >
          Search{" "}
          {startSearch.data.replayed ? "is already in progress or complete" : "started"}.
          We’ll show its result in Search activity below.
        </p>
      ) : null}

      {!summary.isPending && !summary.error ? (
        <>
          <section aria-labelledby="dashboard-cards-heading" className="mb-10">
            <h2 id="dashboard-cards-heading" className="sr-only">
              Your pipeline
            </h2>
            <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
              {dashboardCards(summary.data).map((card) => (
                <li key={card.key}>
                  <DashboardCard card={card} />
                </li>
              ))}
            </ul>
          </section>

          <AttentionArea summary={summary.data} />

          <RecommendedJobs recommendations={summary.data.recommendations} />
          <SearchActivity />
          <PipelineFunnel />
        </>
      ) : null}
    </>
  );
}

/**
 * How many runs the section lists before it states what it hid.
 *
 * Someone who has run discovery every day for a month should not
 * have to scroll past a year of runs to reach the funnel, so the
 * list stops at three rows of the grid. The stop is *stated* rather
 * than silent for the same reason the funnel's unmeasurable stage
 * says "Not measurable": a list that simply ends reads as "these are
 * all of them", which is a claim about the world nobody checked.
 */
const SHOWN_RUNS = 6;

/** The latest scheduled and manually started discovery cycles. */
function SearchActivity() {
  const runs = useQuery({
    queryKey: ["discovery-runs"],
    queryFn: () => api.listDiscoveryRuns(),
    staleTime: 5_000,
    refetchInterval: (query) =>
      query.state.data?.items.some((run) => run.in_progress) ? 5_000 : 30_000,
  });

  return (
    <section aria-labelledby="search-activity-heading" className="mt-8">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-2">
        <div>
          <h2 id="search-activity-heading" className="text-lg font-semibold">
            Search activity
          </h2>
          <p className="mt-1 text-sm text-secondary">
            Recent manual and scheduled discovery runs.
          </p>
        </div>
        <Link
          to="/jobs"
          className="text-sm font-medium underline-offset-4 hover:underline"
        >
          View jobs
        </Link>
      </div>

      {runs.isPending ? <LoadingState label="Loading search activity" /> : null}
      {runs.error ? <DiscoveryActivityError error={runs.error} /> : null}
      {runs.data && runs.data.items.length === 0 ? (
        // The empty state carries the setup link as well: a candidate who
        // has run nothing yet may simply not have finished setup, and
        // "no searches yet" is a truer sentence when it also says why.
        <>
          <p className="rounded-xl border border-dashed border-border p-5 text-sm text-secondary">
            No searches yet. Start one above to fetch jobs that match your preferences.
          </p>
          <SetupHint />
        </>
      ) : null}
      {runs.data && runs.data.items.length > 0 ? (
        <ul className="grid gap-3 md:grid-cols-2">
          {runs.data.items.slice(0, SHOWN_RUNS).map((run) => (
            <li
              key={run.run_id}
              className="rounded-xl border border-border bg-raised p-4"
            >
              <div className="flex items-start justify-between gap-3">
                <div>
                  <p className="font-medium">
                    {discoveryStatusLabel(run.status, run.in_progress)}
                  </p>
                  <p className="mt-1 text-xs text-muted-safe">
                    {run.created_at
                      ? formatTimestamp(run.created_at)
                      : "Time unavailable"}
                  </p>
                </div>
                {run.jobs_discovered !== null ? (
                  <span className="rounded-full bg-accent-subtle px-2.5 py-1 text-xs font-medium">
                    {run.jobs_discovered} found
                  </span>
                ) : null}
              </div>
              {run.error ? (
                <p className="mt-3 text-sm text-status-danger">{run.error}</p>
              ) : run.in_progress ? (
                <p className="mt-3 text-sm text-secondary">
                  Checking sources and applying your filters…
                </p>
              ) : run.jobs_scored !== null ? (
                <p className="mt-3 text-sm text-secondary">
                  {run.jobs_scored} {run.jobs_scored === 1 ? "match" : "matches"} scored
                </p>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {/* What the cap hid, said in the numbers a reader can check. It
          is a fact about the list rather than something to act on, so
          it is published as a status and never as an alert. */}
      {runs.data && runs.data.items.length > SHOWN_RUNS ? (
        <p role="status" className="mt-3 text-sm text-secondary">
          {`Showing the ${SHOWN_RUNS} most recent of ${runs.data.items.length} runs. Older runs are not listed on this page.`}
        </p>
      ) : null}
    </section>
  );
}

function DiscoveryActivityError({ error }: { error: unknown }) {
  const problem = error instanceof ApiProblem ? error : null;
  return (
    <div
      role="alert"
      className="rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
    >
      <p className="font-semibold">Search activity could not be loaded</p>
      <p className="mt-1">
        {problem?.message ??
          (error instanceof Error ? error.message : "Unknown failure.")}
      </p>
      {problem?.traceId ? (
        <p className="mt-1 text-xs text-muted-safe">
          Trace: <code>{problem.traceId}</code>
        </p>
      ) : null}
    </div>
  );
}

function discoveryStatusLabel(status: string, inProgress: boolean): string {
  if (inProgress || status === "RUNNING") return "Search in progress";
  if (status === "COMPLETED") return "Search complete";
  if (status === "FAILED") return "Search failed";
  return sentenceCase(status);
}

function formatTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Time unavailable";
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

/**
 * One of the five pipeline cards.
 *
 * The label, the number, what the number means and the statuses
 * behind it are all inside one bordered card. They were once a
 * bordered `StatCard` with two loose paragraphs under it, and a
 * two-line "Counts:" line then grew out of the card and sat on top of
 * the section heading below — a card whose own explanation overlaps
 * the next thing on the page is worse than no card.
 *
 * The whole card is a `group`, so a screen reader can address it by
 * name ("Needs your input, 1") instead of reading five numbers with no
 * idea which is which.
 */
function DashboardCard({ card }: { card: DashboardCardView }) {
  return (
    <div
      role="group"
      aria-label={card.label}
      className="flex h-full flex-col rounded-lg border border-border-subtle bg-raised p-5 shadow-sm"
    >
      <p className="text-sm font-medium text-secondary">{card.label}</p>
      <p className="mt-2 text-3xl font-semibold tracking-tight text-primary">
        {card.value}
      </p>
      <p className="mt-2 text-xs text-muted-safe">{card.description}</p>
      <p className="mt-2 text-xs text-secondary">
        {card.statuses.length > 0
          ? `Counts: ${card.statuses.map(sentenceCase).join(", ")}`
          : "Counts not stated by the API"}
      </p>
    </div>
  );
}

/**
 * The postings the ranking layer put at the top, for postings the
 * candidate has not acted on.
 *
 * The score is shown as a percentage only because the backend ranked
 * by it and published it; a recommendation with no score cannot exist
 * — one with no stored analysis is not ranked, and therefore is not
 * recommended.
 */
function RecommendedJobs({
  recommendations,
}: {
  recommendations: NonNullable<
    ReturnType<typeof api.dashboardSummary> extends Promise<infer T> ? T : never
  >["recommendations"];
}) {
  return (
    <section aria-labelledby="dashboard-recommended-heading" className="mt-8">
      <h2 id="dashboard-recommended-heading" className="mb-1 text-lg font-semibold">
        Recommended jobs
      </h2>
      <p className="mb-3 text-sm text-secondary">
        The highest-ranked postings you have not shortlisted or applied to.
      </p>

      {recommendations.length === 0 ? (
        // "No recommendations yet" is what a candidate who has not
        // finished setup sees, so it offers the rest of the setup.
        <>
          <p className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-secondary">
            No recommendations yet. Start a job search and the strongest matches appear
            here.
          </p>
          <SetupHint />
        </>
      ) : (
        <ul className="flex flex-col gap-3">
          {recommendations.map((job) => (
            <li
              key={job.job_id}
              className="rounded-lg border border-border-subtle bg-raised p-4 shadow-sm"
            >
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <h3 className="text-base font-semibold">{job.title}</h3>
                  <p className="text-sm text-secondary">{job.company}</p>
                  {job.location ? (
                    <p className="text-sm text-secondary">{job.location}</p>
                  ) : null}
                </div>
                <div className="flex items-center gap-2">
                  <StatusBadge status="info">{fitScoreLabel(job.score)}</StatusBadge>
                  <Link
                    to={`/jobs/${job.job_id}` as never}
                    className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
                  >
                    {`View ${job.job_id}`}
                  </Link>
                </div>
              </div>
              {job.strengths.length > 0 ? (
                <ul
                  aria-label="Strengths"
                  className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm"
                >
                  {job.strengths.map((strength) => (
                    <li key={strength}>✓ Strength: {strength}</li>
                  ))}
                </ul>
              ) : null}
              {job.gaps.length > 0 ? (
                <ul
                  aria-label="Potential gaps"
                  className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-sm"
                >
                  {job.gaps.map((gap) => (
                    <li key={gap}>⚠ Gap: {gap}</li>
                  ))}
                </ul>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/**
 * The funnel, stage by stage.
 *
 * Each row is a table row so a screen reader can read a stage, its
 * count and the statuses behind it as one unit, and so the
 * unmeasurable row is structurally distinct from a measured zero
 * rather than distinguished only by the number's appearance.
 */
function PipelineFunnel() {
  const funnel = useQuery({
    queryKey: ["analytics-funnel"],
    queryFn: () => api.analyticsFunnel(),
    staleTime: 30_000,
  });

  return (
    <section aria-labelledby="dashboard-funnel-heading" className="mt-8">
      <h2 id="dashboard-funnel-heading" className="mb-1 text-lg font-semibold">
        Pipeline funnel
      </h2>
      <p className="mb-3 text-sm text-secondary">
        What each stage of the pipeline holds. A stage this schema cannot count says so
        instead of showing a zero.
      </p>

      {funnel.isPending ? <LoadingState label="Loading pipeline funnel" /> : null}
      {funnel.error ? <FunnelRefusal error={funnel.error} /> : null}

      {funnel.data ? (
        <div className="overflow-x-auto rounded-lg border border-border-subtle">
          <table className="w-full text-sm">
            <caption className="sr-only">
              Pipeline funnel: one row per stage, with the count and the statuses behind
              it
            </caption>
            <thead>
              <tr>
                <th scope="col" className="px-3 py-2 text-left font-medium">
                  Stage
                </th>
                <th scope="col" className="px-3 py-2 text-left font-medium">
                  Count
                </th>
                <th scope="col" className="px-3 py-2 text-left font-medium">
                  Counts these statuses
                </th>
              </tr>
            </thead>
            <tbody>
              {funnel.data.stages.map((stage) => {
                const view = funnelStageView(stage);
                return (
                  <tr key={stage.stage}>
                    <th scope="row" className="px-3 py-2 text-left font-medium">
                      {sentenceCase(stage.stage)}
                    </th>
                    <td className="px-3 py-2">
                      {view.measurable ? (
                        <span>{view.value}</span>
                      ) : (
                        <span>
                          <span className="font-medium">{view.value}</span>
                          {view.note ? (
                            <span className="mt-1 block text-xs text-muted-safe">
                              {view.note}
                            </span>
                          ) : null}
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-secondary">
                      {view.statuses.join(", ")}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}

/**
 * A funnel that could not be counted.
 *
 * Scoped to the funnel section: the summary and the recommendations
 * are independent reads, and one failing must not take the others
 * with it. The backend's `detail` and `trace_id` are shown, because
 * "the funnel is empty" and "the funnel could not be read" are
 * completely different situations for a candidate.
 */
function FunnelRefusal({ error }: { error: unknown }) {
  const problem = error instanceof ApiProblem ? error : null;
  return (
    <div
      role="alert"
      className="rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
    >
      <p className="font-semibold">The funnel could not be counted</p>
      <p className="mt-1">
        {problem?.message ??
          (error instanceof Error ? error.message : "Unknown failure.")}
      </p>
      {problem?.traceId ? (
        <p className="mt-1 text-xs text-muted-safe">
          Trace: <code>{problem.traceId}</code>
        </p>
      ) : null}
      {/* The rest of the page is unaffected, and saying so stops the
          section reading as "there is no funnel data". */}
      <p className="mt-1 text-xs text-muted-safe">
        Your jobs and applications are unaffected.
      </p>
    </div>
  );
}

/**
 * Start a discovery run.
 *
 * The idempotency key is stable for the submission's lifetime so a double
 * click - or a click after a network error the candidate retries - joins
 * the same run rather than starting a second one. That is the backend's
 * contract for `POST /api/search`, not a guess. A fresh search starts a
 * fresh key, because the overrides differ: the same key would replay the
 * first search's outcome and the new one would never run.
 */
function useSearchMutation() {
  const client = useQueryClient();
  const key = useRef<string | null>(null);
  return useMutation({
    mutationFn: (overrides: SearchOverrides) => {
      // Keep the key if the response is lost so retrying joins the same run;
      // mint a fresh one after success so a later search really starts one.
      key.current ??= `search:${createSearchKey()}`;
      return api.startSearch({ idempotency_key: key.current, overrides });
    },
    onSuccess: () => {
      key.current = null;
      void client.invalidateQueries({ queryKey: ["discovery-runs"] });
      void client.invalidateQueries({ queryKey: ["jobs"] });
      void client.invalidateQueries({ queryKey: ["dashboard-summary"] });
    },
  });
}

function createSearchKey(): string {
  return globalThis.crypto?.randomUUID?.() ?? Date.now().toString(36);
}

/** A refusal to start a search, with the rule that refused it. */
function SearchRefusal({ error }: { error: unknown }) {
  const problem = error instanceof ApiProblem ? error : null;
  return (
    <div
      role="alert"
      className="mb-4 rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
    >
      <p className="font-semibold">
        {problem?.rule === "system_stopped"
          ? "Applications are stopped"
          : problem?.isBlocked
            ? "Blocked by policy"
            : "The job search could not start"}
      </p>
      <p className="mt-1">{problem?.message ?? "The job search could not start."}</p>
      {problem?.rule ? (
        <p className="mt-1 text-xs text-muted-safe">
          Rule: <code>{problem.rule}</code>
        </p>
      ) : null}
      {problem?.rule === "system_stopped" ? (
        <p className="mt-2">
          <Link to="/settings" className="text-sm font-medium text-primary">
            Open instant stop settings
          </Link>
        </p>
      ) : null}
    </div>
  );
}

/**
 * The stop banner, read from the same endpoint the worker consults.
 *
 * A stop is the one state that makes the dashboard's numbers
 * misleading rather than merely stale: "in flight" would never move
 * again, and "waiting on you" would sit there implying the run is
 * stuck. So the banner names it plainly and points at the switch, and
 * it reads the live state on mount rather than trusting a copy.
 */
function SystemStopNotice() {
  const [state, setState] = useState<SystemStopState | null>(null);

  useEffect(() => {
    let live = true;
    readSystemStop()
      .then((next) => {
        if (live) setState(next);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);

  if (state?.stopped !== true) return null;

  return (
    <div
      role="alert"
      className="mb-4 rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
    >
      <p className="font-semibold">Applications are stopped</p>
      <p className="mt-1">
        {state.trigger === "stop_file"
          ? "Your deployment's stop file is in place, so no application will be submitted until that file is removed."
          : "Your instant stop is on, so no application will be submitted until you turn it off."}
      </p>
      <p className="mt-2">
        <Link to="/settings" className="text-sm font-medium text-primary">
          Open instant stop settings
        </Link>
      </p>
    </div>
  );
}

/** Re-exported so the empty state vocabulary stays in one place. */
export { EmptyState };
