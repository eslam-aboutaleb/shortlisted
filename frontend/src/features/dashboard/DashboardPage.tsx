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
 */

import { useState } from "react";
import { Link } from "@tanstack/react-router";

import { PageHeader } from "@/components/layout/AppShell";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { ReadinessNotice } from "@/features/shared/ReadinessNotice";
import { StatusBadge } from "@/components/ui/status-badge";
import { ApiProblem } from "@/lib/api";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

import { fitScoreLabel, funnelStageView, sentenceCase } from "@/features/jobs/state";
import { dashboardCards, type DashboardCardView } from "@/features/jobs/types";

import { greetingAt } from "./greeting";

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
        description="Discovery funnel, applications in flight, and anything waiting on you."
        actions={
          <button
            type="button"
            disabled={startSearch.isPending}
            onClick={() => startSearch.mutate()}
            className="rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
          >
            {startSearch.isPending ? "Starting…" : "Start job search"}
          </button>
        }
      />
      <ReadinessNotice />

      <p className="mb-4 text-sm text-secondary">{greetingAt(now)}.</p>

      {summary.isPending ? <LoadingState label="Loading dashboard" /> : null}
      {summary.error ? <ErrorState error={summary.error} /> : null}

      {startSearch.error ? <SearchRefusal error={startSearch.error} /> : null}
      {startSearch.isSuccess ? (
        <p role="status" className="mb-4 rounded-md border border-status-action bg-status-action-surface p-3 text-sm">
          Discovery run queued. New matches will appear on the jobs page.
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

          <RecommendedJobs recommendations={summary.data.recommendations} />
          <PipelineFunnel />
        </>
      ) : null}
    </>
  );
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
      className="flex h-full flex-col rounded-lg border border-border bg-canvas p-4"
    >
      <p className="text-sm text-secondary">{card.label}</p>
      <p className="mt-1 text-2xl font-semibold text-primary">{card.value}</p>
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
        <p className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-secondary">
          No recommendations yet. Start a job search and the strongest matches appear here.
        </p>
      ) : (
        <ul className="flex flex-col gap-3">
          {recommendations.map((job) => (
            <li
              key={job.job_id}
              className="rounded-lg border border-border bg-raised p-4"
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
                <ul aria-label="Strengths" className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm">
                  {job.strengths.map((strength) => (
                    <li key={strength}>✓ Strength: {strength}</li>
                  ))}
                </ul>
              ) : null}
              {job.gaps.length > 0 ? (
                <ul aria-label="Potential gaps" className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-sm">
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
              Pipeline funnel: one row per stage, with the count and the statuses behind it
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
        {problem?.message ?? (error instanceof Error ? error.message : "Unknown failure.")}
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
 * The idempotency key is stable for the page's lifetime so a double
 * click — or a click after a network error the candidate retries —
 * joins the same run rather than starting a second one. That is the
 * backend's contract for `POST /api/search`, not a guess.
 */
function useSearchMutation() {
  const [key] = useState(() => `search:${Date.now().toString(36)}`);
  return useMutation({
    mutationFn: () => api.startSearch({ idempotency_key: key }),
  });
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
        {problem?.isBlocked ? "Blocked by policy" : "The job search could not start"}
      </p>
      <p className="mt-1">{problem?.message ?? "The job search could not start."}</p>
      {problem?.rule ? (
        <p className="mt-1 text-xs text-muted-safe">
          Rule: <code>{problem.rule}</code>
        </p>
      ) : null}
    </div>
  );
}

/** Re-exported so the empty state vocabulary stays in one place. */
export { EmptyState };
