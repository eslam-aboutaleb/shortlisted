/**
 * The jobs list (spec §39, §40).
 *
 * One page of the candidate's postings, narrowed by five filters and
 * extended a page at a time. Three states are rendered from the start
 * and are distinguishable from one another: a loading state that
 * names what it is loading, an empty state that says what to do next,
 * and an error state that repeats the reason the backend gave — with
 * its trace id, because a refused read is worth reporting.
 *
 * **An error is not an empty list.** When the list cannot be read the
 * page shows no "no jobs discovered" heading, because that would be a
 * claim about the candidate's postings that nobody made.
 *
 * **A posting that never stated a salary is never filtered away.** It
 * is not a posting that pays nothing, so a salary floor keeps it and
 * the card labels it "Salary not stated".
 *
 * Actions are the candidate's own. Preparing creates an application in
 * `PREPARE_ONLY` and cannot submit; skipping is a client-side
 * judgement about this view, and the page says so instead of implying
 * a server call it did not make.
 */

import { useEffect, useMemo, useState } from "react";
import { Link } from "@tanstack/react-router";

import { PageHeader } from "@/components/layout/AppShell";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { ReadinessNotice } from "@/features/shared/ReadinessNotice";
import type { ApiProblem, StartResponse } from "@/lib/api";

import { JobCard } from "./JobCard";
import { JobFilterBar } from "./JobFilters";
import {
  jobPageState,
  useAutoFillApplication,
  useJobPages,
  usePrepareApplication,
  useShortlistJob,
  useSkippedJobs,
  useUnshortlistJob,
} from "./queries";
import {
  EMPTY_JOB_FILTERS,
  hasAnyFilter,
  hasLocalFilters,
  passesLocalFilters,
  type JobFilters,
} from "./types";

/** How many postings one page of the list holds. */
const PAGE_SIZE = 20;

/** How long the search box waits for a pause before querying. */
const SEARCH_DEBOUNCE_MS = 250;

export function JobsPage() {
  const [filters, setFilters] = useState<JobFilters>(EMPTY_JOB_FILTERS);
  const [searchText, setSearchText] = useState("");
  const skipped = useSkippedJobs();
  const [notice, setNotice] = useState<string | null>(null);
  const [autoFillResult, setAutoFillResult] = useState<StartResponse | null>(null);
  const [showSkipped, setShowSkipped] = useState(false);

  const query = useJobPages(filters, PAGE_SIZE);
  const page = useMemo(() => jobPageState(query.pages), [query.pages]);
  const shortlist = useShortlistJob();
  const unshortlist = useUnshortlistJob();
  const prepare = usePrepareApplication();
  const autoFill = useAutoFillApplication();

  const visible = useMemo(
    () =>
      page.items
        .filter((job) => showSkipped || !skipped.ids.has(job.id))
        .filter((job) => passesLocalFilters(job, filters)),
    [page.items, skipped.ids, filters, showSkipped],
  );
  const sources = useMemo(
    () => [...new Set(page.items.map((job) => job.source))].sort(),
    [page.items],
  );

  // The search term reaches the query only once the typing pauses.
  // Without this, "backend" fires eight requests and React Query cancels
  // all but the first, so the box would show one letter of what the
  // candidate typed.
  useEffect(() => {
    if (searchText === filters.search) return;
    const timer = window.setTimeout(() => {
      setFilters((current) =>
        current.search === searchText ? current : { ...current, search: searchText },
      );
    }, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [searchText, filters.search]);

  // Search lives in two places: the box shows every keystroke, the
  // query waits for a pause. Clearing only `filters` would leave the
  // typed term in `searchText`, and the effect above would re-apply it
  // to `filters.search` the moment the debounce fired — the list would
  // appear to clear and then silently re-filter. `showSkipped` is
  // deliberately untouched: it is a view toggle over a client-side
  // judgement, not a filter, and clearing it would un-hide postings
  // the candidate deliberately chose to see.
  const resetFilters = () => {
    setFilters(EMPTY_JOB_FILTERS);
    setSearchText("");
  };

  // True only for the very first load of a query. A refetch — a filter
  // changing, a shortlist write invalidating the list — keeps the rows
  // on screen and says it is updating, rather than replacing them with
  // a spinner the candidate did not ask for.
  const firstLoad = query.isPending;
  const busy =
    shortlist.isPending ||
    unshortlist.isPending ||
    prepare.isPending ||
    autoFill.isPending;
  const writeError = (shortlist.error ??
    unshortlist.error ??
    prepare.error ??
    autoFill.error) as ApiProblem | null;
  const localFiltering = hasLocalFilters(filters) || skipped.ids.size > 0;

  return (
    <>
      <PageHeader
        title="Jobs"
        description="Discovered jobs, their fit analysis, and your shortlist."
      />
      <ReadinessNotice />

      {firstLoad ? <LoadingState label="Loading jobs" /> : null}
      {query.error ? <ErrorState error={query.error} /> : null}
      {!firstLoad && query.isFetching && !query.error ? (
        <p role="status" className="mb-3 text-sm text-secondary">
          Updating jobs…
        </p>
      ) : null}

      {!firstLoad && !query.error ? (
        <>
          <JobFilterBar
            filters={filters}
            sources={sources}
            searchText={searchText}
            showReset={hasAnyFilter(filters)}
            onSearchTextChange={setSearchText}
            onChange={(patch) => setFilters((current) => ({ ...current, ...patch }))}
            onReset={resetFilters}
          />

          {writeError ? (
            <div
              role="alert"
              className="mb-4 rounded-lg border border-status-danger bg-status-danger-surface p-4 text-sm"
            >
              <p className="font-semibold">{writeHeading(writeError)}</p>
              <p className="mt-1">{writeError.message}</p>
              {writeError.rule ? (
                <p className="mt-1 text-xs text-muted-safe">
                  Rule: <code>{writeError.rule}</code>
                </p>
              ) : null}
              {writeError.traceId ? (
                <p className="mt-1 text-xs text-muted-safe">
                  Trace: <code>{writeError.traceId}</code>
                </p>
              ) : null}
            </div>
          ) : null}

          {notice ? (
            <p role="status" className="mb-4 text-sm text-secondary">
              {notice}
            </p>
          ) : null}
          {autoFillResult ? (
            <p
              role="status"
              className="mb-4 rounded-lg border border-status-action bg-status-action-surface p-4 text-sm"
            >
              {autoFillResult.pause
                ? "The application needs your input before the agent can continue."
                : "The agent filled supported fields and stopped before submission."}{" "}
              <Link
                to={
                  `/applications/${autoFillResult.application_id}/${autoFillResult.pause ? "browser" : "review"}` as never
                }
                className="font-semibold underline-offset-4 hover:underline"
              >
                {autoFillResult.pause ? "Continue in browser" : "Review answers"}
              </Link>
              <span className="ml-2 text-xs text-secondary">
                Every application answer is checked against CV evidence; you submit it
                yourself.
              </span>
            </p>
          ) : null}

          {page.items.length === 0 ? (
            <EmptyState
              title="No jobs discovered"
              description="Configure your search on the Settings page, then start a job search. Postings with no stated salary are kept and labelled, never hidden."
            />
          ) : visible.length === 0 ? (
            <p
              role="status"
              className="rounded-lg border border-dashed border-border p-6 text-center text-sm text-secondary"
            >
              {skipped.ids.size > 0
                ? "Every posting on this page was skipped. Skipped postings are filtered from this view only — they are still on your jobs page, and reloading brings them back."
                : "No posting on this page matches these filters. Postings with no stated salary are kept, so try widening the salary floor."}
            </p>
          ) : (
            <ul className="flex flex-col gap-4">
              {visible.map((job) => (
                <li key={job.id}>
                  <JobCard
                    job={job}
                    busy={busy}
                    skipped={skipped.ids.has(job.id)}
                    onPrepare={(target) => {
                      setNotice(null);
                      setAutoFillResult(null);
                      prepare.mutate(target, {
                        onSuccess: () =>
                          setNotice(
                            `Prepared an application for ${target.title} in PREPARE_ONLY mode. Nothing is submitted until you approve it.`,
                          ),
                        onError: () => setNotice(null),
                      });
                    }}
                    onAutoFill={(target) => {
                      setNotice(null);
                      setAutoFillResult(null);
                      autoFill.mutate(
                        { job: target },
                        {
                          onSuccess: setAutoFillResult,
                        },
                      );
                    }}
                    onShortlist={(target) => {
                      setNotice(null);
                      shortlist.mutate(target.id);
                    }}
                    onUnshortlist={(target) => {
                      setNotice(null);
                      unshortlist.mutate(target.id);
                    }}
                    onSkip={(target) => {
                      if (skipped.ids.has(target.id)) {
                        setNotice(
                          `Put ${target.title} back in this list. Nothing was changed on the posting.`,
                        );
                        skipped.unskip(target.id);
                        return;
                      }
                      setNotice(
                        `Skipped ${target.title} from this list. Skipped postings are filtered from this view only — the posting itself is unchanged, and reloading brings it back.`,
                      );
                      skipped.skip(target.id);
                    }}
                  />
                </li>
              ))}
            </ul>
          )}

          {skipped.ids.size > 0 ? (
            <div className="mt-4">
              <button
                type="button"
                onClick={() => setShowSkipped((current) => !current)}
                aria-pressed={showSkipped}
                className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
              >
                {showSkipped ? "Hide skipped postings" : "Show skipped postings"}
              </button>
            </div>
          ) : null}

          {localFiltering && page.items.length > 0 ? (
            <p className="mt-4 text-xs text-muted-safe">
              Some filters are applied to the pages loaded in this browser; the API has no
              parameter for them. Clear the filters to see everything the list returned.
            </p>
          ) : null}

          {page.canLoadMore ? (
            <div className="mt-4">
              <button
                type="button"
                onClick={() => void query.fetchNextPage()}
                disabled={query.isFetchingNextPage}
                className="rounded-md border border-border px-4 py-1.5 text-sm font-medium hover:bg-surface-sunken disabled:opacity-50"
              >
                {query.isFetchingNextPage ? "Loading more…" : "Load more jobs"}
              </button>
            </div>
          ) : page.hasMore ? (
            <p className="mt-4 text-sm text-secondary">
              The API reported more postings but sent no cursor to continue from, so this
              view cannot be extended.
            </p>
          ) : null}
        </>
      ) : null}
    </>
  );
}

/** The heading a write refusal gets, from the code the backend chose. */
function writeHeading(error: ApiProblem): string {
  if (error.isBlocked) return "Blocked by policy";
  if (error.needsUserAction) return "Waiting for you";
  if (error.status === 409) return "Refused";
  return "The action could not be completed";
}
