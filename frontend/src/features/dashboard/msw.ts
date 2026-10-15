/**
 * MSW fixtures and handlers for the dashboard (spec §39, §55).
 *
 * The shared handler set (`src/test/handlers.ts`) serves the summary,
 * the funnel and the discovery runs; this module adds the builders
 * and re-exports the problem helper so a test asserts against the
 * RFC 7807 body the backend actually sends.
 */

import { http, HttpResponse } from "msw";

import type { DashboardSummary, DiscoveryRunSummary, FunnelAnalytics } from "@/lib/api";
import { DISCOVERY_RUNS, problem } from "@/test/handlers";

export { problem };

/** The summary a fresh candidate has: work found, nothing applied. */
export function dashboardSummary(
  overrides: Partial<DashboardSummary> = {},
): DashboardSummary {
  return {
    new_matches: 7,
    shortlisted: 3,
    ready_to_apply: 1,
    applied: 0,
    needs_your_input: 0,
    card_statuses: {
      new_matches: ["DISCOVERED", "NORMALIZED", "ENRICHED", "SCORED"],
      shortlisted: ["SHORTLISTED"],
      ready_to_apply: ["READY_FOR_REVIEW"],
      applied: ["SUBMITTED"],
      needs_your_input: ["BLOCKED", "SUBMISSION_UNCERTAIN"],
    },
    recommendations: [],
    ...overrides,
  };
}

/**
 * The funnel skeleton, with the `filtered` stage the schema cannot
 * measure.
 *
 * `count: null` with `supported: false` is the only honest encoding:
 * the discovery pipeline persists no rejected posting, so there is no
 * row to count, and a `0` would claim a measurement nobody took.
 */
export function funnelAnalytics(
  overrides: Partial<FunnelAnalytics> = {},
): FunnelAnalytics {
  return {
    stages: [
      {
        stage: "discovered",
        entity: "jobs",
        statuses: ["DISCOVERED"],
        count: 12,
        supported: true,
      },
      {
        stage: "normalized",
        entity: "jobs",
        statuses: ["NORMALIZED"],
        count: 9,
        supported: true,
      },
      {
        stage: "filtered",
        entity: "jobs",
        statuses: ["REJECTED"],
        count: null,
        supported: false,
        note: "no row holds a filtered-out posting: the pipeline publishes a job.filtered event and records search_runs.jobs_filtered_out, but it persists only the shortlist. This is unmeasured, not zero.",
      },
      {
        stage: "scored",
        entity: "jobs",
        statuses: ["SCORED"],
        count: 7,
        supported: true,
      },
      {
        stage: "shortlisted",
        entity: "jobs",
        statuses: ["SHORTLISTED"],
        count: 3,
        supported: true,
      },
      {
        stage: "ready",
        entity: "applications",
        statuses: ["READY_FOR_REVIEW"],
        count: 1,
        supported: true,
      },
      {
        stage: "applied",
        entity: "applications",
        statuses: ["SUBMITTED"],
        count: 0,
        supported: true,
      },
    ],
    applications_by: [
      {
        dimension: "source",
        column: "jobs.source",
        groups: [
          { key: "greenhouse", count: 2 },
          { key: "example", count: 1 },
        ],
        truncated: false,
      },
    ],
    top: 10,
    ...overrides,
  };
}

/**
 * The run list a test wants served, newest first.
 *
 * Passed through verbatim, because the order *is* the fixture: the
 * dashboard keeps the most recent runs and says how many it hid, so
 * a test that steers the cap builds the list the backend would have
 * answered with rather than relying on the handler to arrange one.
 */
export function discoveryRuns(items: DiscoveryRunSummary[]): DiscoveryRunSummary[] {
  return items;
}

/** Handlers for the three endpoints the dashboard reads. */
export function dashboardHandlers(
  options: {
    summary?: DashboardSummary;
    funnel?: FunnelAnalytics;
    /** The runs `GET /api/discovery/runs` answers with. */
    runs?: DiscoveryRunSummary[];
  } = {},
) {
  return [
    http.get("/api/dashboard/summary", () =>
      HttpResponse.json(options.summary ?? dashboardSummary()),
    ),
    http.get("/api/analytics/funnel", () =>
      HttpResponse.json(options.funnel ?? funnelAnalytics()),
    ),
    // Optional, and defaulted to the shared eight-run fixture, so the
    // `dashboardHandlers({ summary })` calls elsewhere keep working
    // and every dashboard test still has a search activity to read.
    http.get("/api/discovery/runs", () =>
      HttpResponse.json({ items: options.runs ?? DISCOVERY_RUNS }),
    ),
  ];
}
