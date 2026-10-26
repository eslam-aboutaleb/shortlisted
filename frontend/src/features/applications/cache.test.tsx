/**
 * What an application action leaves stale (spec §75).
 *
 * The dashboard's cards and the funnel are nothing *but* counts of the
 * statuses an application's own transitions move: one more submitted,
 * one fewer ready to apply. A skip, a failure, a retry or a submit that
 * invalidated only its own detail and the list left those two screens
 * reporting numbers the click had already made untrue.
 *
 * `isInvalidated` is react-query's own record of which keys a mutation
 * marked stale, so these assertions read the decision rather than
 * inferring it from the order of network calls — which is the same
 * distinction the transition tests below make.
 */

import { describe, expect, it, beforeAll, afterEach } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { server } from "@/test/server";

import {
  applicationDetail,
  applicationHandlers,
  applicationList,
  applicationSummary,
  reviewHandlers,
  reviewPlan,
} from "./msw";
import {
  applicationKeys,
  useFailApplication,
  useRetryApplication,
  useSkipApplication,
  useSubmitApplication,
} from "./queries";

// These assertions drive the hooks directly rather than a screen, so
// this file answers the API itself instead of borrowing the page
// renderer's listener.
beforeAll(() => {
  server.listen({ onUnhandledRequest: "bypass" });
});

afterEach(() => {
  server.resetHandlers();
});

function wrapper(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

/** Seed the reads the transitions move, so the decision is observable. */
function seedDerivedReads(client: QueryClient): void {
  client.setQueryData(["dashboard-summary"], { total: 1 });
  client.setQueryData(["analytics-funnel"], { funnel: [] });
}

describe("what a transition invalidates", () => {
  it.each([
    ["skip", useSkipApplication],
    ["fail", useFailApplication],
    ["retry", useRetryApplication],
  ])("marks the derived reads stale after a %s", async (_event, useTransitionHook) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const detail = applicationDetail({ status: "READY_FOR_REVIEW", plan: reviewPlan() });
    server.use(...reviewHandlers({ detail }));
    client.setQueryData(applicationKeys.detail("app-1"), { ...detail });
    seedDerivedReads(client);

    const { result } = renderHook(() => useTransitionHook("app-1"), {
      wrapper: wrapper(client),
    });
    await act(async () => {
      await result.current.mutateAsync({});
    });

    // Both counts read the statuses this transition moved out of, so
    // both have to be re-read rather than trusted to remember
    // themselves.
    expect(client.getQueryState(["dashboard-summary"])?.isInvalidated).toBe(true);
    expect(client.getQueryState(["analytics-funnel"])?.isInvalidated).toBe(true);
  });

  it("marks the derived reads stale after a submit", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const detail = applicationDetail({ status: "READY_FOR_REVIEW", plan: reviewPlan() });
    server.use(
      ...reviewHandlers({ detail }),
      ...applicationHandlers({
        list: applicationList([applicationSummary({ id: "app-1" })]),
      }),
    );
    client.setQueryData(applicationKeys.detail("app-1"), { ...detail });
    seedDerivedReads(client);

    const { result } = renderHook(() => useSubmitApplication("app-1"), {
      wrapper: wrapper(client),
    });
    await act(async () => {
      await result.current.mutateAsync({
        approval: { approved: true, eeo_legal: "skipped", notes: "" },
        resumeId: "resume-1",
        previewToken: "fixture-preview-v1",
      });
    });

    expect(client.getQueryState(["dashboard-summary"])?.isInvalidated).toBe(true);
    expect(client.getQueryState(["analytics-funnel"])?.isInvalidated).toBe(true);
  });
});
