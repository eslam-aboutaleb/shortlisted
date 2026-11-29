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
 * **Unknown salary stays unknown.** The default keeps it for review; the
 * candidate can explicitly exclude unknown salary or unavailable FX.
 *
 * **"Not interested" is a decision the server keeps.** Dismissing a
 * posting and undoing it are writes to their own endpoint, so the
 * posting leaves the list because the server stops offering it — a
 * dismissed card never arrives here, which is why this page holds no
 * skip set of its own and filters nothing beyond what it already
 * narrowed.
 */

import { useMutation } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useRouterState } from "@tanstack/react-router";
import { useSettings } from "@/features/settings/queries";

import { PageHeader } from "@/components/layout/AppShell";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { ReadinessNotice } from "@/features/shared/ReadinessNotice";
import { api } from "@/lib/api";
import type { ApiProblem, AutoApplyMode, JobSummary, StartResponse } from "@/lib/api";
import { useStartBatch, useAutomationCapabilities } from "@/features/automation/queries";

import { JobCard } from "./JobCard";
import { JobFilterBar } from "./JobFilters";
import {
  jobPageState,
  useAutoFillApplication,
  useClearNotInterested,
  useJobPages,
  useMarkNotInterested,
  usePrepareApplication,
  useShortlistJob,
  useUnshortlistJob,
} from "./queries";
import {
  INITIAL_MULTI_SELECT_STATE,
  clearJobSelection,
  selectAllJobs,
  toggleJobSelected,
  toggleSelectMode,
  type MultiSelectState,
} from "./state";
import {
  EMPTY_JOB_FILTERS,
  hasAnyFilter,
  validSalaryFilter,
  validResidenceFilter,
  type JobFilters,
} from "./types";

/** How many postings one page of the list holds. */
const PAGE_SIZE = 20;

/** How long the search box waits for a pause before querying. */
const SEARCH_DEBOUNCE_MS = 250;

export function JobsPage() {
  const navigate = useNavigate();
  const searchString = useRouterState({ select: (state) => state.location.searchStr });
  const savedSettings = useSettings();
  const filters = useMemo<JobFilters>(() => {
    const params = new URLSearchParams(searchString);
    // TanStack preserves numeric-looking strings as JSON in the URL.
    const read = (key: string): string | null => {
      const text = params.get(key);
      if (text?.startsWith('"')) {
        try {
          const value: unknown = JSON.parse(text);
          if (typeof value === "string") return value;
        } catch {
          /* Keep malformed text visible for correction. */
        }
      }
      return text;
    };
    const saved = Object.entries(savedSettings.data?.salary_floors ?? {})[0];
    const [currency, period] = saved?.[0].split("/") ?? ["USD", "MONTH"];
    return {
      status: read("status") ?? "",
      source: read("source") ?? "",
      search: read("search") ?? "",
      remoteType: read("remote_type") ?? "",
      salaryFloor: params.has("salary_amount")
        ? (read("salary_amount") ?? "")
        : saved
          ? String(saved[1])
          : "",
      salaryCurrency: read("salary_currency") ?? currency ?? "USD",
      salaryPeriod: read("salary_period") ?? period ?? "MONTH",
      salaryUnknown: read("salary_unknown") ?? "INCLUDE_WITH_LABEL",
      eligibilityCountry:
        read("eligibility_country") ?? savedSettings.data?.eligibility_country ?? "",
      eligibilityPolicy:
        read("eligibility_policy") ??
        savedSettings.data?.eligibility_policy ??
        "ALLOW_UNKNOWN_FOR_REVIEW",
    };
  }, [searchString, savedSettings.data]);
  const setFilters = useCallback(
    (next: JobFilters | ((current: JobFilters) => JobFilters)) => {
      const value = typeof next === "function" ? next(filters) : next;
      void navigate({
        to: "/jobs",
        search: {
          status: value.status || undefined,
          source: value.source || undefined,
          search: value.search || undefined,
          remote_type: value.remoteType || undefined,
          salary_amount: value.salaryFloor,
          salary_currency: value.salaryCurrency ?? "USD",
          salary_period: value.salaryPeriod ?? "MONTH",
          salary_unknown: value.salaryUnknown ?? "INCLUDE_WITH_LABEL",
          eligibility_country: value.eligibilityCountry ?? "",
          eligibility_policy: value.eligibilityPolicy ?? "ALLOW_UNKNOWN_FOR_REVIEW",
        },
      });
    },
    [filters, navigate],
  );
  const [searchText, setSearchText] = useState(filters.search);
  useEffect(() => setSearchText(filters.search), [filters.search]);
  const [notice, setNotice] = useState<string | null>(null);
  const [autoFillResult, setAutoFillResult] = useState<StartResponse | null>(null);
  const [multiSelect, setMultiSelect] = useState<MultiSelectState>(
    INITIAL_MULTI_SELECT_STATE,
  );
  const [showBatchModal, setShowBatchModal] = useState(false);
  const [batchMode, setBatchMode] = useState<AutoApplyMode>("REVIEW_EACH");
  const [batchConsent, setBatchConsent] = useState(false);
  const [batchStartedId, setBatchStartedId] = useState<string | null>(null);

  const query = useJobPages(
    filters,
    PAGE_SIZE,
    !savedSettings.isPending,
    String(savedSettings.data?.version ?? 0),
  );
  const page = useMemo(() => jobPageState(query.pages), [query.pages]);
  const shortlist = useShortlistJob();
  const unshortlist = useUnshortlistJob();
  const excludeCompany = useMutation({
    mutationFn: (company: string) => api.recordDecision("exclude_company", company),
  });
  const markNotInterested = useMarkNotInterested();
  const restoreInterest = useClearNotInterested();
  const prepare = usePrepareApplication();
  const autoFill = useAutoFillApplication();
  const startBatch = useStartBatch();
  const capabilities = useAutomationCapabilities();
  const batchAvailable =
    capabilities.data?.modes.some(
      (item) => item.mode === batchMode && item.batch_available,
    ) ?? false;

  const handleStartBatch = () => {
    if (multiSelect.selectedIds.size === 0) return;
    if (!batchAvailable) return;
    if (batchMode === "AUTO_APPLY_ELIGIBLE" && !batchConsent) return;

    const idempotencyKey = `batch-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
    startBatch.mutate(
      {
        job_ids: Array.from(multiSelect.selectedIds),
        idempotency_key: idempotencyKey,
        mode: batchMode,
      },
      {
        onSuccess: (run) => {
          setBatchStartedId(run.id);
          setShowBatchModal(false);
          setBatchConsent(false);
          setMultiSelect(INITIAL_MULTI_SELECT_STATE);
          setNotice(
            `Started batch run for ${run.total} jobs in ${batchMode} mode. View its progress in the Automation tab.`,
          );
        },
      },
    );
  };

  const visible = page.items;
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
      if (filters.search === searchText) return;
      setFilters((current) =>
        current.search === searchText ? current : { ...current, search: searchText },
      );
      // A new search is a new question, so the notice about the last
      // write is no longer the answer to what is on screen.
      setNotice(null);
    }, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [searchText, filters.search, setFilters]);

  // Search lives in two places: the box shows every keystroke, the
  // query waits for a pause. Clearing only `filters` would leave the
  // typed term in `searchText`, and the effect above would re-apply it
  // to `filters.search` the moment the debounce fired — the list would
  // appear to clear and then silently re-filter.
  const resetFilters = () => {
    setFilters(EMPTY_JOB_FILTERS);
    setSearchText("");
    // A cleared filter bar is a new question too, so the notice about
    // the last write is retired with the filters it no longer matches.
    setNotice(null);
  };

  // True only for the very first load of a query. A refetch — a filter
  // changing, a shortlist write invalidating the list — keeps the rows
  // on screen and says it is updating, rather than replacing them with
  // a spinner the candidate did not ask for.
  const firstLoad =
    query.isPending && validSalaryFilter(filters) && validResidenceFilter(filters);
  // The decision writes are actions too: while one is in flight the
  // card it is about is still on screen, and a second click would ask
  // the server for a decision that is already recorded.
  const busy =
    shortlist.isPending ||
    unshortlist.isPending ||
    markNotInterested.isPending ||
    restoreInterest.isPending ||
    prepare.isPending ||
    autoFill.isPending ||
    startBatch.isPending;
  const writeError = (shortlist.error ??
    unshortlist.error ??
    markNotInterested.error ??
    restoreInterest.error ??
    prepare.error ??
    autoFill.error ??
    startBatch.error) as ApiProblem | null;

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
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <button
              type="button"
              onClick={() => setMultiSelect(toggleSelectMode)}
              className={`rounded-md border px-3 py-1.5 text-sm font-medium transition-colors ${
                multiSelect.isSelectMode
                  ? "border-primary bg-primary-surface text-primary"
                  : "border-border hover:bg-surface-sunken"
              }`}
              aria-pressed={multiSelect.isSelectMode}
            >
              {multiSelect.isSelectMode ? "Cancel selection" : "Select jobs"}
            </button>
            {multiSelect.isSelectMode ? (
              <span className="text-sm text-secondary">
                {multiSelect.selectedIds.size} selected
              </span>
            ) : null}
          </div>

          <JobFilterBar
            filters={filters}
            sources={sources}
            searchText={searchText}
            showReset={hasAnyFilter(filters)}
            onSearchTextChange={setSearchText}
            onChange={(patch) => {
              setFilters((current) => ({ ...current, ...patch }));
              setNotice(null);
            }}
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
            <div
              role="status"
              className="mb-4 rounded-lg border border-border bg-surface p-4 text-sm text-secondary"
            >
              <p>{notice}</p>
              {batchStartedId ? (
                <p className="mt-2 text-xs">
                  <Link
                    to="/automation"
                    className="font-semibold text-primary underline-offset-4 hover:underline"
                  >
                    View batch runs in Automation &rarr;
                  </Link>
                </p>
              ) : null}
            </div>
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

          {!validSalaryFilter(filters) || !validResidenceFilter(filters) ? (
            <p role="status">
              Correct the salary amount or residence country to update results.
            </p>
          ) : page.items.length === 0 ? (
            <EmptyState
              title={hasAnyFilter(filters) ? "No matching jobs" : "No jobs discovered"}
              description={
                hasAnyFilter(filters)
                  ? "No saved posting matches these filters. Widen the filters or configure your search on the Settings page."
                  : "Configure your search on the Settings page, then start a job search."
              }
            />
          ) : (
            <ul className="flex flex-col gap-4">
              {visible.map((job) => (
                <li key={job.id}>
                  <JobCard
                    job={job}
                    busy={busy}
                    selectable={multiSelect.isSelectMode}
                    selected={multiSelect.selectedIds.has(job.id)}
                    onToggleSelect={(id) =>
                      setMultiSelect((curr) => toggleJobSelected(curr, id))
                    }
                    onExcludeCompany={(target) => {
                      setNotice(null);
                      setAutoFillResult(null);
                      excludeCompany.mutate(target.company, {
                        onSuccess: () =>
                          setNotice(
                            `${target.company} is excluded from later searches. You can undo it on the Decisions page.`,
                          ),
                      });
                    }}
                    onNotInterested={(target) => {
                      setNotice(null);
                      setAutoFillResult(null);
                      markNotInterested.mutate(
                        { jobId: target.id },
                        { onSuccess: () => setNotice(dismissalNotice(target)) },
                      );
                    }}
                    onRestoreInterest={(target) => {
                      setNotice(null);
                      setAutoFillResult(null);
                      restoreInterest.mutate(target.id, {
                        onSuccess: () => setNotice(restorationNotice(target)),
                      });
                    }}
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
                  />
                </li>
              ))}
            </ul>
          )}

          {multiSelect.isSelectMode ? (
            <div
              role="region"
              aria-label="Batch actions"
              className="sticky bottom-4 z-20 mt-6 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-raised p-4 shadow-lg backdrop-blur"
            >
              <div className="flex items-center gap-3">
                <span className="text-sm font-medium">
                  {multiSelect.selectedIds.size} selected
                </span>
                <button
                  type="button"
                  onClick={() =>
                    setMultiSelect((curr) =>
                      selectAllJobs(
                        curr,
                        visible.map((j) => j.id),
                      ),
                    )
                  }
                  className="text-xs text-primary underline-offset-4 hover:underline"
                >
                  Select all on page ({visible.length})
                </button>
                {multiSelect.selectedIds.size > 0 ? (
                  <button
                    type="button"
                    onClick={() => setMultiSelect(clearJobSelection)}
                    className="text-xs text-muted-safe underline-offset-4 hover:underline"
                  >
                    Clear
                  </button>
                ) : null}
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={multiSelect.selectedIds.size === 0 || startBatch.isPending}
                  onClick={() => setShowBatchModal(true)}
                  className="rounded-md bg-primary px-4 py-1.5 text-sm font-medium text-on-primary hover:bg-primary-hover disabled:opacity-50"
                >
                  Apply to selected ({multiSelect.selectedIds.size})
                </button>
              </div>
            </div>
          ) : null}

          {showBatchModal ? (
            <div
              role="dialog"
              aria-labelledby="batch-modal-title"
              aria-modal="true"
              className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
            >
              <div className="w-full max-w-md rounded-xl border border-border bg-raised p-6 shadow-xl">
                <h3 id="batch-modal-title" className="text-lg font-semibold">
                  Start batch application
                </h3>
                <p className="mt-2 text-sm text-secondary">
                  You are starting a batch for {multiSelect.selectedIds.size} selected job
                  {multiSelect.selectedIds.size === 1 ? "" : "s"}.
                </p>

                <div className="mt-4">
                  <label
                    htmlFor="batch-mode-select"
                    className="block text-sm font-medium"
                  >
                    Processing Mode
                  </label>
                  <select
                    id="batch-mode-select"
                    value={batchMode}
                    onChange={(e) => {
                      setBatchMode(e.target.value as AutoApplyMode);
                      setBatchConsent(false);
                    }}
                    className="mt-1 block w-full rounded-md border border-border bg-surface px-3 py-2 text-sm focus:border-primary focus:outline-none"
                  >
                    <option value="REVIEW_EACH">
                      Review each (Safe: fills forms, stops before submit)
                    </option>
                    <option
                      value="AUTO_APPLY_ELIGIBLE"
                      disabled={
                        !capabilities.data?.modes.find(
                          (item) => item.mode === "AUTO_APPLY_ELIGIBLE",
                        )?.batch_available
                      }
                    >
                      Automated submission — unavailable
                    </option>
                    <option
                      value="PREPARE_ONLY"
                      disabled={
                        !capabilities.data?.modes.find(
                          (item) => item.mode === "PREPARE_ONLY",
                        )?.batch_available
                      }
                    >
                      Prepare packets only
                    </option>
                  </select>
                </div>

                {batchMode === "AUTO_APPLY_ELIGIBLE" ? (
                  <div className="mt-4 rounded-lg border border-status-warning bg-status-warning-surface p-3 text-xs text-secondary">
                    <p className="font-semibold text-status-warning">
                      Autonomous Submission Notice
                    </p>
                    <p className="mt-1">
                      The assistant will attempt to submit applications autonomously for
                      eligible jobs. It will immediately pause if CAPTCHA, MFA, sensitive
                      questions, or unknown terms are encountered.
                    </p>
                    <label className="mt-3 flex items-start gap-2 font-medium">
                      <input
                        type="checkbox"
                        checked={batchConsent}
                        onChange={(e) => setBatchConsent(e.target.checked)}
                        className="mt-0.5 h-4 w-4 rounded border-border text-primary focus:ring-primary"
                      />
                      <span>
                        I confirm and authorize autonomous submissions for this batch.
                      </span>
                    </label>
                  </div>
                ) : null}

                {startBatch.error ? (
                  <p role="alert" className="mt-3 text-xs text-status-danger">
                    Failed to start batch: {startBatch.error.message}
                  </p>
                ) : null}

                <div className="mt-6 flex justify-end gap-3">
                  <button
                    type="button"
                    onClick={() => {
                      setShowBatchModal(false);
                      setBatchConsent(false);
                    }}
                    disabled={startBatch.isPending}
                    className="rounded-md border border-border px-4 py-2 text-sm font-medium hover:bg-surface-sunken disabled:opacity-50"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    onClick={handleStartBatch}
                    disabled={
                      startBatch.isPending ||
                      (batchMode === "AUTO_APPLY_ELIGIBLE" && !batchConsent) ||
                      !batchAvailable
                    }
                    className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-on-primary hover:bg-primary-hover disabled:opacity-50"
                  >
                    {startBatch.isPending
                      ? "Starting…"
                      : `Start Batch (${multiSelect.selectedIds.size})`}
                  </button>
                </div>
              </div>
            </div>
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

/**
 * What a dismissal earned, in the candidate's own reading of it.
 *
 * One sentence, three facts: what was dismissed, what it changes (the
 * list and the recommendations, until the candidate restores it), and
 * what it leaves alone (the posting). No timing is claimed — the list
 * re-reads itself after the write and the server is what moves the card
 * out of it, so "until you restore it" is a statement about the
 * decision rather than a promise about when the row disappears.
 */
function dismissalNotice(job: JobSummary): string {
  return `Dismissed ${job.title}. It will not appear in your list or recommendations until you restore it, and the posting itself was never changed.`;
}

/** What undoing a dismissal earned: the decision is gone, the posting is back. */
function restorationNotice(job: JobSummary): string {
  return `Restored ${job.title}. It is back in your list and recommendations, and the posting itself was never changed.`;
}

/** The heading a write refusal gets, from the code the backend chose. */
function writeHeading(error: ApiProblem): string {
  if (error.isBlocked) return "Blocked by policy";
  if (error.needsUserAction) return "Waiting for you";
  if (error.status === 409) return "Refused";
  return "The action could not be completed";
}
